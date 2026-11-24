"""Callback authorization, durable receipts and interrupted CPG operations.

Every provider request is intercepted by CPGHTTPStubMixin, including OAuth.
"""

import io
import json
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from cart.models import Cart, CartItem
from orders.choices import OrderStatus, PaymentStatus
from orders.models import Order
from orders.services import create_order, expire_due_orders
from payments.gateways.torobpay import TorobPayGateway
from payments.gateways.torobpay_client import TorobPayError, parse_response
from payments.gateways.torobpay_data import token_fingerprint
from payments.models import Payment
from payments.services import PaymentError, create_payment_for_order, process_callback
from payments.test_torobpay import CPGTestCase
from payments.torobpay_services import (
    _advance,
    _begin_step,
    _claim,
    _end_step,
    _run,
    bind_recovered_token,
    reconcile_payment,
)


class CallbackReceiptTests(CPGTestCase):
    def post_callback(self, payment, data=None, *, request_id=None):
        return self.client.post(
            reverse(
                "payments:torobpay_callback", args=[request_id or payment.request_id]
            ),
            urlencode(self.callback_data(payment) if data is None else data),
            content_type="application/x-www-form-urlencoded",
        )

    def test_pending_reconciliation_never_verifies_without_success_callback(self):
        payment = self.start()
        for state in ("NEW", "IPG", "W_FOR_VERIFY"):
            with self.subTest(state=state):
                self.outcome(payment, state)
                payment = reconcile_payment(payment)
                self.assertEqual(payment.status, PaymentStatus.PENDING)
                self.assertEqual(payment.order.status, OrderStatus.PENDING_PAYMENT)
                self.assertEqual(payment.order.payment_status, PaymentStatus.PENDING)
                self.assertFalse(payment.order.is_paid)
                self.assertFalse(payment.metadata["torobpay"]["receipt_seen"])
                self.assertFalse(self.api_calls("verify"))
                self.assertFalse(self.api_calls("settle"))
        self.assertEqual(len(self.api_calls("status")), 3)

    def test_success_post_after_initial_pending_persists_before_verify_and_pays_after_settle(
        self,
    ):
        payment = self.start()
        reconcile_payment(payment)
        self.assertFalse(self.api_calls("verify"))
        self.outcome(payment, "W_FOR_VERIFY")

        def verify(record):
            current = Payment.objects.get(pk=payment.pk)
            self.assertTrue(current.metadata["torobpay"]["receipt_seen"])
            self.assertEqual(
                current.metadata["torobpay"]["callback_receipt"][
                    "merchant_transaction_id"
                ],
                str(payment.request_id),
            )
            self.assertFalse(Order.objects.get(pk=self.order.pk).is_paid)
            return self.server_response(record, "verify")

        def settle(record):
            current = Payment.objects.get(pk=payment.pk)
            self.assertIsNotNone(current.verified_at)
            self.assertFalse(Order.objects.get(pk=self.order.pk).is_paid)
            self.assertIsNone(current.settle_confirmed_at)
            return self.server_response(record, "settle")

        self.responses["verify"], self.responses["settle"] = [verify], [settle]
        response = self.post_callback(payment)
        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(response.status_code, 303)
        self.assertTrue(payment.is_successful)
        self.assertTrue(self.order.is_paid)
        self.assertIsNotNone(payment.settle_confirmed_at)
        self.assertEqual(len(self.api_calls("verify")), 1)
        self.assertEqual(len(self.api_calls("settle")), 1)

    def test_callback_during_read_lease_survives_stale_metadata_and_is_consumed(self):
        payment = self.start()
        _, lease = _claim(payment, "reconcile")
        _begin_step(lease, "status")
        pending = TorobPayGateway().status(lease.payment)
        self.outcome(payment, "W_FOR_VERIFY")
        response = self.post_callback(payment)
        self.assertEqual(response.status_code, 303)
        accepted = Payment.objects.get(pk=payment.pk)
        receipt = deepcopy(accepted.metadata["torobpay"]["callback_receipt"])
        self.assertTrue(accepted.metadata["torobpay"]["receipt_seen"])
        self.assertEqual(
            accepted.metadata["torobpay"]["active_operation"]["id"], lease.operation_id
        )
        self.assertFalse(self.api_calls("verify"))
        # lease.payment was loaded before the POST. Its stale response must
        # merge into the fresh locked row rather than erase the callback.
        _end_step(lease, "status", status=pending, observed_at=timezone.now())
        self.assertEqual(
            lease.payment.metadata["torobpay"]["callback_receipt"], receipt
        )
        result = _run(lease)
        self.assertTrue(result.is_successful)
        self.assertEqual(result.metadata["torobpay"]["callback_receipt"], receipt)
        self.assertEqual(len(self.api_calls("verify")), 1)
        self.assertEqual(len(self.api_calls("settle")), 1)

    def test_callback_after_status_application_waits_safely_for_next_worker(self):
        payment = self.start()
        _, lease = _claim(payment, "reconcile")
        _begin_step(lease, "status")
        pending = TorobPayGateway().status(lease.payment)
        _end_step(lease, "status", status=pending, observed_at=timezone.now())
        self.outcome(payment, "W_FOR_VERIFY")
        self.post_callback(payment)
        # _advance holds a pre-callback snapshot; _finish must preserve the
        # newer receipt even when this worker decides only to wait.
        result = _advance(lease, TorobPayGateway(), pending)
        self.assertTrue(result.metadata["torobpay"]["receipt_seen"])
        self.assertFalse(self.api_calls("verify"))
        self.assertTrue(reconcile_payment(payment).is_successful)
        self.assertEqual(len(self.api_calls("verify")), 1)

    def test_receipt_commit_survives_failure_to_claim_processing(self):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")
        with patch(
            "payments.torobpay_services._claim",
            side_effect=PaymentError("synthetic claim failure"),
        ):
            with self.assertRaises(PaymentError):
                process_callback(payment, self.callback_data(payment))
        current = Payment.objects.get(pk=payment.pk)
        self.assertTrue(current.metadata["torobpay"]["receipt_seen"])
        self.assertEqual(current.callback_count, 1)
        self.assertFalse(self.api_calls("verify"))
        self.assertTrue(reconcile_payment(payment).is_successful)

    def test_duplicate_post_keeps_first_receipt_and_does_not_duplicate_financial_actions(
        self,
    ):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")
        self.post_callback(payment)
        payment.refresh_from_db()
        first_receipt = deepcopy(payment.metadata["torobpay"]["callback_receipt"])
        self.post_callback(payment)
        payment.refresh_from_db()
        self.assertEqual(payment.callback_count, 2)
        self.assertEqual(
            payment.metadata["torobpay"]["callback_receipt"], first_receipt
        )
        self.assertTrue(payment.is_successful)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(len(self.api_calls("verify")), 1)
        self.assertEqual(len(self.api_calls("settle")), 1)

    def test_invalid_or_missing_callback_fields_never_create_a_receipt(self):
        payment = self.start()
        good = self.callback_data(payment)
        invalid = [
            {key: value for key, value in good.items() if key != missing}
            for missing in good
        ]
        invalid += [
            {**good, "transactionId": str(uuid4())},
            {**good, "amount": "1"},
            {**good, "state": "VERIFY"},
            {**good, "transactionId": "not-a-uuid"},
        ]
        for data in invalid:
            with self.subTest(fields=list(data)):
                self.assertEqual(self.post_callback(payment, data).status_code, 400)
        self.assertEqual(
            self.post_callback(payment, request_id=uuid4()).status_code, 404
        )
        payment.refresh_from_db()
        self.assertEqual(payment.callback_count, 0)
        self.assertFalse(payment.metadata["torobpay"]["receipt_seen"])
        self.assertNotIn("callback_receipt", payment.metadata["torobpay"])
        self.assertFalse(payment.order.is_paid)
        self.assertFalse(self.api_calls("verify"))

    def test_failed_callback_with_pending_status_does_not_authorize_verify(self):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")
        self.post_callback(payment, self.callback_data(payment, state="FAILED"))
        payment.refresh_from_db()
        self.assertFalse(payment.metadata["torobpay"]["receipt_seen"])
        self.assertEqual(payment.status, PaymentStatus.PENDING)
        self.assertFalse(payment.order.is_paid)
        self.assertFalse(self.api_calls("verify"))

    def test_callback_path_cannot_target_another_same_amount_attempt(self):
        payment = self.start()
        cart = Cart.objects.get(user=self.customer)
        CartItem.objects.create(cart=cart, variant=self.variant, quantity=1)
        other_order = create_order(
            customer=self.customer, cart=cart, address=self.address
        )
        other = create_payment_for_order(other_order, gateway_name="torobpay")
        response = self.post_callback(payment, request_id=other.request_id)
        self.assertEqual(response.status_code, 400)
        for attempt in (payment, other):
            attempt.refresh_from_db()
            self.assertEqual(attempt.callback_count, 0)
            self.assertFalse(attempt.metadata["torobpay"]["receipt_seen"])
        self.assertFalse(self.api_calls("verify"))

    def test_failed_duplicate_does_not_erase_valid_success_receipt(self):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")
        payment = self.queue_callback(payment)
        receipt = deepcopy(payment.metadata["torobpay"]["callback_receipt"])
        result = process_callback(payment, self.callback_data(payment, state="FAILED"))
        self.assertTrue(result.is_successful)
        self.assertEqual(result.metadata["torobpay"]["callback_receipt"], receipt)
        self.assertEqual(
            result.metadata["torobpay"]["last_callback"]["state"], "FAILED"
        )
        self.assertEqual(len(self.api_calls("verify")), 1)

    def test_definite_verify_rejection_keeps_receipt_and_allows_later_reconciliation(
        self,
    ):
        payment = self.start()
        self.responses["verify"] = [self.error(1053, message="invalid order state")]
        self.post_callback(payment)
        payment.refresh_from_db()
        data = payment.metadata["torobpay"]
        verify = next(
            step
            for step in data["active_operation"]["steps"]
            if step["operation"] == "verify"
        )
        self.assertEqual(verify["outcome"], "rejected")
        self.assertEqual(verify["code"], 1053)
        self.assertEqual(verify["http_status"], 400)
        self.assertEqual(verify["provider_message"], "invalid order state")
        self.assertFalse(data.get("uncertain_mutation"))
        self.assertTrue(data["receipt_seen"])
        self.assertFalse(payment.order.is_paid)
        self.outcome(payment, "W_FOR_VERIFY")
        recovered = reconcile_payment(payment)
        self.assertTrue(recovered.is_successful)
        self.assertEqual(len(self.api_calls("verify")), 2)
        self.assertEqual(len(self.api_calls("settle")), 1)

    def test_error_code_is_not_lost_when_optional_provider_message_is_null(self):
        body = json.dumps(
            {
                "successful": False,
                "error": {
                    "code": 1053,
                    "message": "invalid order state",
                    "data": None,
                    "user_message": None,
                },
            }
        ).encode()
        with self.assertRaises(TorobPayError) as caught:
            parse_response(400, body, operation="verify")
        self.assertEqual(caught.exception.code, 1053)
        self.assertEqual(caught.exception.outcome, "rejected")

    def test_legacy_rejected_verify_does_not_block_later_success_callback(self):
        payment = self.start()
        payment.metadata["torobpay"]["active_operation"] = {
            "id": str(uuid4()),
            "kind": "reconcile",
            "status": "rejected",
            "steps": [
                {
                    "operation": "verify",
                    "outcome": "rejected",
                    "http_status": 400,
                    "code": 1053,
                }
            ],
        }
        payment.save(update_fields=["metadata"])
        self.outcome(payment, "W_FOR_VERIFY")
        self.post_callback(payment)
        payment.refresh_from_db()
        self.assertTrue(payment.is_successful)
        self.assertFalse(payment.metadata["torobpay"].get("uncertain_mutation"))
        self.assertEqual(len(self.api_calls("verify")), 1)

    def test_malformed_http_400_remains_uncertain_and_success_callback_cannot_force_retry(
        self,
    ):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")
        self.responses["verify"] = [self.http_response(status=400, body=b"not-json")]
        self.post_callback(payment)
        payment.refresh_from_db()
        data = payment.metadata["torobpay"]
        verify = next(
            step
            for step in data["active_operation"]["steps"]
            if step["operation"] == "verify"
        )
        self.assertEqual(
            (verify["outcome"], verify["code"], verify["http_status"]),
            ("unknown", None, 400),
        )
        self.assertEqual(verify["failure_kind"], "malformed_response")
        self.assertEqual(data["uncertain_mutation"]["operation"], "verify")
        self.post_callback(payment)
        self.assertEqual(len(self.api_calls("verify")), 1)
        self.assertFalse(Order.objects.get(pk=self.order.pk).is_paid)
        # The historical final NULL is compatible with a transient verify
        # uncertainty: an authenticated REVERT clears it, without another POST.
        self.outcome(payment, "FAILED")
        failed = reconcile_payment(payment)
        self.assertEqual(failed.status, PaymentStatus.FAILED)
        self.assertFalse(failed.metadata["torobpay"].get("uncertain_mutation"))
        self.assertFalse(failed.reservation_hold)

    def test_network_timeout_retains_receipt_and_recovers_only_from_verified_status(
        self,
    ):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")
        self.responses["verify"] = [TimeoutError("synthetic-private-timeout-detail")]
        self.post_callback(payment)
        payment.refresh_from_db()
        receipt = deepcopy(payment.metadata["torobpay"]["callback_receipt"])
        self.assertEqual(
            payment.metadata["torobpay"]["uncertain_mutation"]["operation"], "verify"
        )
        reconcile_payment(payment)
        self.assertEqual(len(self.api_calls("verify")), 1)
        self.assertFalse(self.api_calls("settle"))
        self.outcome(payment, "W_FOR_SETTLE")
        recovered = reconcile_payment(payment)
        self.assertTrue(recovered.is_successful)
        self.assertEqual(recovered.metadata["torobpay"]["callback_receipt"], receipt)
        self.assertEqual(len(self.api_calls("verify")), 1)
        self.assertEqual(len(self.api_calls("settle")), 1)

    def test_missing_callback_after_deadline_requires_review_without_verification_or_refund(
        self,
    ):
        payment = self.start()
        Order.objects.filter(pk=self.order.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        payment = reconcile_payment(payment)
        self.assert_review(payment)
        self.assertEqual(
            payment.metadata["torobpay"]["active_operation"]["reason"],
            "callback_missing_after_deadline",
        )
        self.assertFalse(self.api_calls("verify"))
        self.assertFalse(self.api_calls("cancel"))
        self.assertFalse(self.api_calls("revert"))
        self.assertEqual(expire_due_orders(), 0)

    def test_predeadline_callback_can_finish_after_deadline_while_expiration_runs(self):
        payment = self.start()
        deadline = self.order.expires_at
        self.outcome(payment, "W_FOR_VERIFY")
        with patch(
            "payments.torobpay_services.timezone.now",
            return_value=deadline - timedelta(seconds=2),
        ):
            _claim(payment, "reconcile")
        with patch(
            "payments.torobpay_services.timezone.now",
            return_value=deadline - timedelta(seconds=1),
        ):
            self.assertEqual(self.post_callback(payment).status_code, 303)
        Payment.objects.filter(pk=payment.pk).update(
            reconciliation_lease_expires_at=deadline
        )
        with patch(
            "payments.torobpay_services.timezone.now",
            return_value=deadline + timedelta(seconds=1),
        ):
            self.assertEqual(expire_due_orders(), 0)
        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertTrue(payment.is_successful)
        self.assertTrue(self.order.is_paid)
        self.assertFalse(self.order.inventory_released)
        self.assertGreater(payment.settle_confirmed_at, deadline)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 4)

    def test_command_apply_obeys_callback_gate(self):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")
        output = io.StringIO()
        call_command(
            "reconcile_torobpay_payments",
            apply=True,
            payment_id=[payment.pk],
            stdout=output,
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.PENDING)
        self.assertFalse(self.api_calls("verify"))
        self.assertFalse(self.api_calls("settle"))
        self.assertIn("callback_required", output.getvalue())


class SimulatedProcessExit(BaseException):
    """Bypass normal error handling to exercise committed crash recovery."""


class CallbackRecoveryTests(CPGTestCase):
    def recover_expired_lease(self, payment):
        Payment.objects.filter(pk=payment.pk).update(
            reconciliation_lease_expires_at=timezone.now() - timedelta(seconds=1)
        )
        return reconcile_payment(payment)

    def interrupted_operation(self, operation, *, persist_response):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")

        def interrupted(lease, current_operation, **kwargs):
            if current_operation == operation:
                if persist_response:
                    _end_step(lease, current_operation, **kwargs)
                raise SimulatedProcessExit()
            return _end_step(lease, current_operation, **kwargs)

        with patch("payments.torobpay_services._end_step", side_effect=interrupted):
            with self.assertRaises(SimulatedProcessExit):
                process_callback(payment, self.callback_data(payment))
        current = Payment.objects.get(pk=payment.pk)
        self.assertTrue(current.metadata["torobpay"]["receipt_seen"])
        self.assertFalse(Order.objects.get(pk=self.order.pk).is_paid)
        recovered = self.recover_expired_lease(payment)
        self.assertTrue(recovered.is_successful)
        self.assertTrue(recovered.order.is_paid)
        self.assertEqual(recovered.transaction_id, "txn-001")
        self.assertEqual(
            recovered.metadata["torobpay"]["merchant_transaction_id"],
            str(payment.request_id),
        )
        self.assertIsNotNone(recovered.settle_confirmed_at)
        self.assertEqual(len(self.api_calls("verify")), 1)
        self.assertEqual(len(self.api_calls("settle")), 1)

    def test_verify_success_then_exit_before_persisting_response(self):
        self.interrupted_operation("verify", persist_response=False)

    def test_verify_success_then_exit_after_persisting_response(self):
        self.interrupted_operation("verify", persist_response=True)

    def test_settle_success_then_exit_before_persisting_response(self):
        self.interrupted_operation("settle", persist_response=False)

    def test_settle_success_then_exit_after_persisting_response(self):
        self.interrupted_operation("settle", persist_response=True)

    def test_recover_verify_status_with_distinct_provider_id_without_repeating_verify(
        self,
    ):
        payment = self.start()
        self.outcome(payment, "W_FOR_SETTLE")
        recovered = reconcile_payment(payment)
        self.assertTrue(recovered.is_successful)
        self.assertEqual(recovered.transaction_id, "txn-001")
        self.assertFalse(self.api_calls("verify"))
        self.assertEqual(len(self.api_calls("settle")), 1)

    def test_recover_settle_status_without_any_new_mutation(self):
        payment = self.start()
        self.outcome(payment, "ONGOING")
        recovered = reconcile_payment(payment)
        self.assertTrue(recovered.is_successful)
        self.assertEqual(recovered.transaction_id, "txn-001")
        self.assertFalse(self.api_calls("verify"))
        self.assertFalse(self.api_calls("settle"))

    def test_rebinding_existing_token_cannot_reset_confirmed_provider_receipt(self):
        payment = self.pay(self.start())
        before = Payment.objects.values().get(pk=payment.pk)
        requests_before = len(self.requests)
        repeated = bind_recovered_token(
            payment, payment.provider_token, actor=self.staff()
        )
        self.assertTrue(repeated.is_successful)
        self.assertEqual(Payment.objects.values().get(pk=payment.pk), before)
        self.assertEqual(len(self.requests), requests_before)

    def test_confirmed_verify_with_stale_pending_merchant_reference_is_not_repeated(
        self,
    ):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")
        self.responses["status"] = [
            lambda record: self.server_response(record, "status"),
            self.http_response(
                {
                    "successful": True,
                    "response": {
                        "status": "PENDING",
                        "amount": int(payment.amount) * 10,
                        "transactionId": str(payment.request_id),
                    },
                }
            ),
        ]
        waiting = process_callback(payment, self.callback_data(payment))
        self.assertFalse(waiting.order.is_paid)
        self.assertIsNotNone(waiting.verified_at)
        self.assertFalse(waiting.metadata["torobpay"].get("manual_block"))
        recovered = reconcile_payment(payment)
        self.assertTrue(recovered.is_successful)
        self.assertEqual(len(self.api_calls("verify")), 1)
        self.assertEqual(len(self.api_calls("settle")), 1)

    def test_confirmed_settle_with_stale_verify_status_waits_without_repeating_settle(
        self,
    ):
        payment = self.start()
        self.outcome(payment, "W_FOR_VERIFY")
        stale_verify = self.http_response(
            {
                "successful": True,
                "response": {
                    "status": "VERIFY",
                    "amount": int(payment.amount) * 10,
                    "transactionId": "txn-001",
                },
            }
        )
        self.responses["status"] = [
            lambda record: self.server_response(record, "status"),
            lambda record: self.server_response(record, "status"),
            stale_verify,
        ]
        waiting = process_callback(payment, self.callback_data(payment))
        self.assertFalse(waiting.order.is_paid)
        self.assertTrue(waiting.metadata["torobpay"]["explicit_settle"])
        self.responses["status"] = [stale_verify]
        reconcile_payment(payment)
        self.assertEqual(len(self.api_calls("settle")), 1)
        recovered = reconcile_payment(payment)
        self.assertTrue(recovered.is_successful)
        self.assertEqual(len(self.api_calls("verify")), 1)
        self.assertEqual(len(self.api_calls("settle")), 1)

    def test_swapped_same_amount_token_cannot_bind_another_orders_first_provider_id(
        self,
    ):
        payment = self.start()
        cart = Cart.objects.get(user=self.customer)
        CartItem.objects.create(cart=cart, variant=self.variant, quantity=1)
        other_order = create_order(
            customer=self.customer, cart=cart, address=self.address
        )
        other_payment = create_payment_for_order(other_order, gateway_name="torobpay")
        self.outcome(other_payment, "ONGOING")
        Payment.objects.filter(pk=payment.pk).update(
            provider_token=other_payment.provider_token,
            authority=token_fingerprint("synthetic-unrelated-token"),
        )
        # authority is unique, so move the other attempt's fingerprint out of
        # the way before simulating a corrupt token AND authority association.
        Payment.objects.filter(pk=other_payment.pk).update(
            authority=token_fingerprint("synthetic-other-placeholder")
        )
        Payment.objects.filter(pk=payment.pk).update(
            authority=token_fingerprint(other_payment.provider_token)
        )
        result = reconcile_payment(payment)
        self.assert_review(result)
        self.assertEqual(
            result.metadata["torobpay"]["manual_block"], "remote_transaction_mismatch"
        )
        self.assertFalse(result.transaction_id)
        self.assertIsNone(result.settle_confirmed_at)
        self.assertFalse(result.order.is_paid)
        self.assertFalse(self.api_calls("verify"))
        self.assertFalse(self.api_calls("settle"))

    def test_first_verified_provider_id_needs_independent_token_creation_binding(self):
        payment = self.start()
        self.outcome(payment, "W_FOR_SETTLE")
        payment.metadata["creation"]["responses"] = []
        payment.save(update_fields=["metadata"])
        reviewed = reconcile_payment(payment)
        self.assert_review(reviewed)
        self.assertIsNone(reviewed.settle_confirmed_at)
        self.assertFalse(self.api_calls("settle"))

    def test_callback_only_receipt_does_not_turn_provider_revert_into_paid_order(self):
        payment = self.start()
        self.outcome(payment, "FAILED")
        failed = process_callback(payment, self.callback_data(payment))
        self.assertTrue(failed.metadata["torobpay"]["receipt_seen"])
        self.assertEqual(failed.status, PaymentStatus.FAILED)
        self.assertFalse(failed.order.is_paid)
        self.assertFalse(failed.reservation_hold)
        self.assertIsNone(failed.settle_confirmed_at)
        Order.objects.filter(pk=self.order.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(expire_due_orders(), 1)
        self.assertEqual(expire_due_orders(), 0)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 5)
        self.assertFalse(self.api_calls("verify"))
        self.assertFalse(self.api_calls("cancel"))
        self.assertFalse(self.api_calls("revert"))

    def test_unsuccessful_callback_and_revert_use_existing_failure_policy(self):
        payment = self.start()
        self.outcome(payment, "FAILED")
        failed = process_callback(payment, self.callback_data(payment, state="FAILED"))
        self.assertEqual(failed.status, PaymentStatus.FAILED)
        self.assertEqual(failed.order.status, OrderStatus.PAYMENT_FAILED)
        self.assertFalse(failed.metadata["torobpay"]["receipt_seen"])
        self.assertFalse(failed.reservation_hold)
        self.assertFalse(self.api_calls("verify"))
        self.assertFalse(self.api_calls("settle"))
