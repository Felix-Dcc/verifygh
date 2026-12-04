"""Admin > System: payment callbacks that were verified but never applied.

The overview only counted them ("N webhooks failed to process"), with no way to
see which they were, retry them or clear the ones that move no money. This is
that view. Reading needs PAYMENT_VIEW; retrying or dismissing can change a
wallet, so it needs WALLET_ADJUST and is recorded as an admin action.
"""

from __future__ import annotations

from collections import Counter

from django.db import transaction
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.constants import AdminPermission
from apps.adminapi.views import AdminBase
from apps.audit.services import record_admin_action
from apps.common.errors import NotFound, ValidationFailed
from apps.payments import services
from apps.payments.models import PaymentWebhookEvent

#: Enough to work a backlog; the summary covers everything regardless.
LIST_LIMIT = 200


def _failed():
    return PaymentWebhookEvent.objects.filter(processed=False, signature_valid=True)


def _short_error(text: str) -> str:
    return (text or "").splitlines()[0][:160] if text else ""


def _payment_for(event: PaymentWebhookEvent):
    """The payment a callback is about. A failed one is never linked, so look it up."""
    if event.payment is not None:
        return event.payment
    if not event.reference:
        return None
    from apps.payments.models import Payment

    return Payment.objects.select_related("user").filter(reference=event.reference).first()


def _row(event: PaymentWebhookEvent) -> dict:
    payment = _payment_for(event)
    payload = event.payload or {}
    raw = payload.get("raw") if isinstance(payload.get("raw"), str) else None
    return {
        "id": str(event.pk),
        "provider": event.provider,
        "event_type": event.event_type,
        "event_id": event.event_id,
        "reference": event.reference,
        "error": event.processing_error[:500],
        "created_at": event.created_at.isoformat(),
        "payload_preview": (raw[:600] if raw else str(payload)[:600]),
        "payment": None if payment is None else {
            "reference": payment.reference,
            "status": payment.status,
            "amount": str(payment.amount),
            "user_email": payment.user.email,
            "credited": payment.credited_at is not None,
        },
    }


class WebhookEventsView(AdminBase, APIView):
    required_permission = AdminPermission.PAYMENT_VIEW

    def get(self, request):
        failed = _failed().select_related("payment__user").order_by("-created_at")
        groups = Counter(
            (e.provider, e.event_type, _short_error(e.processing_error))
            for e in _failed().only("provider", "event_type", "processing_error")
        )
        return Response({
            "count": sum(groups.values()),
            "groups": [
                {"provider": p, "event_type": t, "error": err, "count": n}
                for (p, t, err), n in groups.most_common()
            ],
            "results": [_row(e) for e in failed[:LIST_LIMIT]],
        })


class WebhookEventRetryView(AdminBase, APIView):
    required_permission = AdminPermission.WALLET_ADJUST

    def post(self, request, pk=None):
        events = [_get(pk)] if pk else list(_failed().order_by("created_at")[:LIST_LIMIT])
        results = []
        for event in events:
            applied, message = services.retry_webhook(event)
            results.append({"id": str(event.pk), "applied": applied, "message": message})
        applied = sum(1 for r in results if r["applied"])
        if events:
            record_admin_action(
                admin=request.user, action="WEBHOOK_RETRY", target=events[0] if pk else None,
                reason=f"Retried {len(events)} failed payment callback(s); {applied} applied",
                after={"retried": len(events), "applied": applied}, request=request,
            )
        return Response({"retried": len(events), "applied": applied,
                         "still_failing": _failed().count(), "results": results})


class WebhookEventDismissView(AdminBase, APIView):
    required_permission = AdminPermission.WALLET_ADJUST

    def post(self, request, pk):
        note = str(request.data.get("note", "") or "").strip()
        if len(note) < 5:
            raise ValidationFailed("Say why this callback needs no action (at least 5 characters).")
        event = _get(pk)
        payment = _payment_for(event)
        if payment is not None and payment.credited_at is None \
                and payment.status not in ("FAILED", "CANCELLED", "EXPIRED"):
            raise ValidationFailed(
                "This callback belongs to a payment that is still open. Retry it, "
                "or settle the payment first.")
        with transaction.atomic():
            services.dismiss_webhook(event, admin=request.user, note=note[:500])
            record_admin_action(admin=request.user, action="WEBHOOK_DISMISS", target=event,
                                reason=note[:500], request=request)
        return Response({"id": str(event.pk), "dismissed": True})


def _get(pk) -> PaymentWebhookEvent:
    event = _failed().select_related("payment__user").filter(pk=pk).first()
    if event is None:
        raise NotFound("No failed callback with that id.")
    return event
