"""The backend's sender of alert messages and proposal notices. It dispatches each new alert event into one delivery
per matching channel (and one for email), and each newly waiting proposal the same way, once, then sends the due
deliveries, each in its own transaction that holds the delivery's row, so two senders never send the same one. A failed
try is retried on RETRY_DELAYS, and given up after MAX_ATTEMPTS. A proposal notice is not sent once the proposal no
longer waits. Each message's secret is opened by the executor's vault door: a door that does not answer is a failed try
too."""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, exists, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.access.models import RoleGrant
from app.agents.models import AgentSession, ToolCall
from app.alerts.models import Alert, AlertEvent
from app.approvals.models import APPROVAL_RISK_CLASSES, Approval
from app.approvals.views import LIVE, STATE
from app.auth.models import User
from app.core.config import Settings, get_settings
from app.inventory.models import Server, ServerGroup
from app.notify import messages, proposal_messages, transports
from app.notify.messages import EventView
from app.notify.models import (
    NotificationChannel,
    NotificationDelivery,
    NotificationEmail,
    NotificationSettings,
    ProposalDispatch,
)
from app.notify.proposal_messages import ProposalView
from app.notify.transports import DeliveryFailed, EmailConfig
from app.vault.crypto import VaultError
from app.vault.door import door, reason_of

logger = logging.getLogger(__name__)

# Seconds to wait after tries 1 to 5. The sixth failed try gives up.
RETRY_DELAYS = (30, 120, 300, 900, 2400)
MAX_ATTEMPTS = 6
EVERY = 5.0
# An event the sender first sees later than this (the backend was down) is dispatched without deliveries.
TOO_OLD = timedelta(hours=1)
KEEP = timedelta(days=30)
BATCH = 50
PRUNE_EVERY = timedelta(hours=1)


def _matches(min_severity: str, severity: str) -> bool:
    return min_severity == "warning" or severity == "critical"


def matches_proposal(setting: str, risk_class: str) -> bool:
    """Whether a Proposals setting hears of a proposal of the risk class."""
    if setting == "all":
        return True
    if setting == "change":
        return risk_class in ("change", "destructive")
    return setting == "destructive" and risk_class == "destructive"


async def email_recipients(db: AsyncSession, server_group_id: UUID) -> list[str]:
    """The Owners and the group's Admins whose accounts are not disabled, plus the extra addresses of the email
    settings: lowercased, sorted, each once."""
    admin_here = exists().where(
        RoleGrant.user_id == User.id, RoleGrant.server_group_id == server_group_id, RoleGrant.role == "admin"
    )
    query = select(User.email).where(User.disabled_at.is_(None), or_(User.platform_role == "owner", admin_here))
    accounts = (await db.scalars(query)).all()
    extra = await db.scalar(select(NotificationEmail.extra_addresses).where(NotificationEmail.id == 1)) or []
    return sorted({address.lower() for address in [*accounts, *extra]})


async def proposal_recipients(
    db: AsyncSession, server_group_id: UUID, session_user_id: UUID, own_session_approvals: bool
) -> list[str]:
    """The proposal's approvers: the Owners and the group's Admins whose accounts are not disabled, lowercased, sorted,
    each once. No extra address gets a proposal. The person of the agent session is left out where the group forbids
    own-session approvals, as they could not act on it."""
    admin_here = exists().where(
        RoleGrant.user_id == User.id, RoleGrant.server_group_id == server_group_id, RoleGrant.role == "admin"
    )
    query = select(User.email).where(User.disabled_at.is_(None), or_(User.platform_role == "owner", admin_here))
    if not own_session_approvals:
        query = query.where(User.id != session_user_id)
    return sorted({address.lower() for address in (await db.scalars(query)).all()})


class _Dropped(Exception):
    """The delivery is not sent. `tried_fails`: one tried before becomes failed instead of being deleted."""

    def __init__(self, tried_fails: bool) -> None:
        self.tried_fails = tried_fails


def _failed(delivery: NotificationDelivery, code: str, now: datetime) -> None:
    """Counts a failed try: the delivery is retried on RETRY_DELAYS, or failed after MAX_ATTEMPTS."""
    delivery.attempts += 1
    delivery.last_error = code
    if delivery.attempts >= MAX_ATTEMPTS:
        delivery.state = "failed"
    else:
        delivery.next_attempt_at = now + timedelta(seconds=RETRY_DELAYS[delivery.attempts - 1])


class Sender:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        settings: Settings | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._settings = settings or get_settings()
        self._clock = clock

    async def dispatch(self) -> int:
        """Queues the deliveries of every undispatched event, oldest first, BATCH events per transaction. Returns how
        many events it dispatched."""
        total = 0
        while count := await self._dispatch_batch():
            total += count
            if count < BATCH:
                break
        return total

    async def _dispatch_batch(self) -> int:
        now = self._clock()
        async with self._sessions() as db:
            query = (
                select(AlertEvent.id, AlertEvent.at, Alert.severity)
                .join(Alert, Alert.id == AlertEvent.alert_id)
                .where(AlertEvent.dispatched_at.is_(None))
                .order_by(AlertEvent.at, AlertEvent.id)
                .limit(BATCH)
                # Only the events are locked: the API role may not lock alerts.
                .with_for_update(of=AlertEvent, skip_locked=True)
            )
            events = (await db.execute(query)).all()
            if not events:
                return 0
            channels = (
                await db.execute(
                    select(NotificationChannel.id, NotificationChannel.min_severity).where(NotificationChannel.enabled)
                )
            ).all()
            email = await db.scalar(select(NotificationEmail).where(NotificationEmail.id == 1))
            targets: list[tuple[UUID | None, str]] = list(channels)
            if email is not None and email.enabled:
                targets.append((None, email.min_severity))
            rows = [
                {"event_id": event_id, "channel_id": channel_id, "state": "pending", "next_attempt_at": now,
                 "created_at": now}
                for event_id, at, severity in events
                if now - at <= TOO_OLD
                for channel_id, min_severity in targets
                if _matches(min_severity, severity)
            ]
            if rows:
                await db.execute(insert(NotificationDelivery).on_conflict_do_nothing(), rows)
            ids = [event_id for event_id, _, _ in events]
            await db.execute(update(AlertEvent).where(AlertEvent.id.in_(ids)).values(dispatched_at=now))
            await db.commit()
            return len(events)

    async def dispatch_proposals(self) -> int:
        """Queues the deliveries of every waiting proposal not dispatched yet, oldest first, BATCH per transaction, and
        marks each one so it gets one notice only. Returns how many proposals this sender marked."""
        total = 0
        while True:
            seen, marked = await self._dispatch_proposals_batch()
            total += marked
            if seen < BATCH:
                return total

    async def _dispatch_proposals_batch(self) -> tuple[int, int]:
        now = self._clock()
        async with self._sessions() as db:
            dispatched = exists().where(ProposalDispatch.tool_call_id == ToolCall.id)
            has_approval = exists().where(Approval.tool_call_id == ToolCall.id)
            query = (
                select(ToolCall.id)
                .where(ToolCall.state == "pending", STATE == "waiting", has_approval, ~dispatched)
                .order_by(ToolCall.created_at, ToolCall.id)
                .limit(BATCH)
            )
            found = (await db.scalars(query)).all()
            if not found:
                return 0, 0
            channels = (
                await db.execute(
                    select(NotificationChannel.id, NotificationChannel.proposal_notices).where(
                        NotificationChannel.enabled
                    )
                )
            ).all()
            email = await db.scalar(select(NotificationEmail).where(NotificationEmail.id == 1))
            targets: list[tuple[UUID | None, str]] = list(channels)
            if email is not None and email.enabled:
                targets.append((None, email.proposal_notices))
            marked = 0
            for tool_call_id in found:
                # Another sender that marked it first sends it; this one waits for that mark's commit, then skips it.
                claim = insert(ProposalDispatch).values(tool_call_id=tool_call_id, dispatched_at=now)
                if await db.scalar(claim.on_conflict_do_nothing().returning(ProposalDispatch.tool_call_id)) is None:
                    continue
                marked += 1
                found_view = await proposal_view(db, tool_call_id, now)
                if found_view is None:
                    continue  # lapsed, or a server was removed: only the mark stays
                risk_class = found_view[0].risk_class
                rows = [
                    {"proposal_id": tool_call_id, "channel_id": channel_id, "state": "pending",
                     "next_attempt_at": now, "created_at": now}
                    for channel_id, setting in targets
                    if matches_proposal(setting, risk_class)
                ]
                if rows:
                    await db.execute(insert(NotificationDelivery).on_conflict_do_nothing(), rows)
            await db.commit()
            return len(found), marked

    async def send_due(self) -> int:
        """Tries the due deliveries, one transaction each, at most BATCH of them. Returns how many it tried."""
        tried = 0
        while tried < BATCH and await self._send_one():
            tried += 1
        return tried

    async def _send_one(self) -> bool:
        now = self._clock()
        async with self._sessions() as db:
            query = (
                select(NotificationDelivery)
                .where(NotificationDelivery.state == "pending", NotificationDelivery.next_attempt_at <= now)
                .order_by(NotificationDelivery.next_attempt_at, NotificationDelivery.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            delivery = await db.scalar(query)
            if delivery is None:
                return False
            try:
                await self._deliver(db, delivery, now)
            except _Dropped as dropped:
                if dropped.tried_fails and delivery.attempts > 0:
                    delivery.state = "failed"  # it keeps the error of its last try
                else:
                    await db.delete(delivery)
            except DeliveryFailed as failure:
                _failed(delivery, failure.code, now)
            except Exception:
                # A bug or a row of an unexpected shape: it counts as a try, so the deliveries behind it still go.
                logger.exception("Could not send delivery %s", delivery.id)
                delivery_id = delivery.id
                # The transaction may be aborted: the row is read again, still held, in a new one.
                await db.rollback()
                delivery = await db.scalar(query.where(NotificationDelivery.id == delivery_id))
                if delivery is None:
                    return True  # another sender holds it now
                _failed(delivery, "internal", now)
            else:
                delivery.state = "delivered"
                delivery.delivered_at = now
            await db.commit()
            return True

    async def _deliver(self, db: AsyncSession, delivery: NotificationDelivery, now: datetime) -> None:
        if delivery.proposal_id is not None:
            found = await proposal_view(db, delivery.proposal_id, now)
            if found is None:
                raise _Dropped(tried_fails=True)  # it no longer waits
            await self._deliver_proposal(db, delivery, *found)
            return
        view, server_group_id = await _event_view(db, delivery.event_id)
        if delivery.channel_id is None:
            await self._send_email(db, view, server_group_id)
            return
        channel, secret = await _channel(db, delivery.channel_id)
        allow_http = self._settings.webhook_allow_http
        if channel.kind == "webhook_json":
            await transports.post_json(secret["url"], messages.generic_json(view), allow_http=allow_http)
        elif channel.kind == "webhook_slack":
            await transports.post_json(secret["url"], {"text": messages.chat_text(view)}, allow_http=allow_http)
        else:
            await transports.send_telegram(secret["bot_token"], secret["chat_id"], messages.chat_text(view))

    async def _deliver_proposal(
        self,
        db: AsyncSession,
        delivery: NotificationDelivery,
        view: ProposalView,
        server_group_id: UUID,
        session_user_id: UUID,
        own_session_approvals: bool,
    ) -> None:
        if delivery.channel_id is None:
            config = await self._email_config(db)
            recipients = await proposal_recipients(db, server_group_id, session_user_id, own_session_approvals)
            if not recipients:
                raise _Dropped(tried_fails=False)
            subject, body = proposal_messages.email_subject(view), proposal_messages.email_body(view)
            await transports.send_email(config, recipients, subject, body)
            return
        channel, secret = await _channel(db, delivery.channel_id)
        allow_http = self._settings.webhook_allow_http
        if channel.kind == "webhook_json":
            await transports.post_json(secret["url"], proposal_messages.generic_json(view), allow_http=allow_http)
        elif channel.kind == "webhook_slack":
            text = proposal_messages.chat_text(view)
            await transports.post_json(secret["url"], {"text": text}, allow_http=allow_http)
        else:
            await transports.send_telegram(secret["bot_token"], secret["chat_id"], proposal_messages.chat_text(view))

    async def _send_email(self, db: AsyncSession, view: EventView, server_group_id: UUID) -> None:
        config = await self._email_config(db)
        recipients = await email_recipients(db, server_group_id)
        await transports.send_email(config, recipients, messages.email_subject(view), messages.email_body(view))

    async def _email_config(self, db: AsyncSession) -> EmailConfig:
        email = await db.scalar(select(NotificationEmail).where(NotificationEmail.id == 1))
        if email.host is None or email.from_address is None:
            raise DeliveryFailed("email_not_set_up")
        try:
            password = "" if email.password is None else (await door().email_password()).reveal().decode()
        except VaultError as error:
            raise DeliveryFailed(reason_of(error)) from None
        return EmailConfig(
            host=email.host,
            port=email.port,
            security=email.security,
            username=email.username or "",
            password=password,
            from_name=email.from_name,
            from_address=email.from_address,
        )

    async def prune(self) -> int:
        """Deletes the deliveries created and the proposals' marks made more than KEEP ago. Returns how many
        deliveries."""
        before = self._clock() - KEEP
        async with self._sessions() as db:
            result = await db.execute(delete(NotificationDelivery).where(NotificationDelivery.created_at < before))
            await db.execute(delete(ProposalDispatch).where(ProposalDispatch.dispatched_at < before))
            await db.commit()
            return result.rowcount

    async def run(self) -> None:
        """Dispatches, sends and (once an hour) prunes every EVERY seconds until cancelled. A failure is logged and the
        loop goes on."""
        pruned_at: datetime | None = None
        while True:
            try:
                await self.dispatch()
                await self.dispatch_proposals()
                await self.send_due()
                if pruned_at is None or self._clock() - pruned_at >= PRUNE_EVERY:
                    await self.prune()
                    pruned_at = self._clock()
            except Exception:
                # The exception is the database's or a bug's: the transports never carry a secret in theirs.
                logger.exception("The notification sender failed, will retry")
            await asyncio.sleep(EVERY)


async def _channel(db: AsyncSession, channel_id: UUID) -> tuple[NotificationChannel, dict[str, str]]:
    """The channel and its opened secret."""
    channel = await db.get(NotificationChannel, channel_id)
    try:
        secret = json.loads((await door().channel_secret(channel.id)).reveal())
    except VaultError as error:
        raise DeliveryFailed(reason_of(error)) from None
    return channel, secret


async def proposal_view(
    db: AsyncSession, tool_call_id: UUID, now: datetime
) -> tuple[ProposalView, UUID, UUID, bool] | None:
    """The proposal as a notice tells it, with its group's ID, its agent session's user ID and the group's
    own_session_approvals. None when it no longer waits, has lapsed (a live row past its expiry), or has no group or a
    removed server: no notice goes out for it."""
    query = (
        select(ToolCall, AgentSession.user_id, User.name)
        .join(AgentSession, AgentSession.id == ToolCall.session_id)
        .join(User, User.id == AgentSession.user_id)
        .where(ToolCall.id == tool_call_id, ToolCall.state == "pending", STATE == "waiting")
    )
    found = (await db.execute(query)).first()
    if found is None:
        return None
    call, session_user_id, person = found
    live = (await db.scalars(select(Approval).where(Approval.tool_call_id == call.id, LIVE))).all()
    if not live or any(row.server_id is None or row.expires_at <= now for row in live):
        return None
    groups = (
        await db.execute(
            select(ServerGroup.id, ServerGroup.name, ServerGroup.own_session_approvals)
            .join(Server, Server.server_group_id == ServerGroup.id)
            .where(Server.id.in_({row.server_id for row in live}))
            .distinct()
        )
    ).all()
    if len(groups) != 1:
        return None
    [(group_id, group_name, own_session_approvals)] = groups
    app_url = await db.scalar(select(NotificationSettings.app_url).where(NotificationSettings.id == 1))
    ordered = sorted(live, key=lambda row: (row.step, row.server_name.lower(), str(row.server_id)))
    view = ProposalView(
        id=call.id,
        risk_class=max((row.risk_class for row in live), key=APPROVAL_RISK_CLASSES.index),
        step_count=len({row.step for row in live}),
        servers=list(dict.fromkeys(row.server_name for row in ordered)),
        group_name=group_name,
        person=person,
        expires_at=min(row.expires_at for row in live),
        url=None if app_url is None else f"{app_url}/approvals?proposal={call.id}",
    )
    return view, group_id, session_user_id, own_session_approvals


async def _event_view(db: AsyncSession, event_id: UUID) -> tuple[EventView, UUID]:
    """The event as the messages tell it, and its server's group, in one query."""
    query = (
        select(AlertEvent, Alert, Server.name, Server.server_group_id, ServerGroup.name)
        .join(Alert, Alert.id == AlertEvent.alert_id)
        .join(Server, Server.id == Alert.server_id)
        .join(ServerGroup, ServerGroup.id == Server.server_group_id)
        .where(AlertEvent.id == event_id)
    )
    event, alert, server_name, server_group_id, group_name = (await db.execute(query)).one()
    view = EventView(
        event_id=event.id,
        kind=event.kind,
        at=event.at,
        alert_id=alert.id,
        severity=alert.severity,
        rule_name=alert.rule_name,
        metric=alert.metric,
        comparison=alert.comparison,
        threshold=alert.threshold,
        duration_seconds=alert.duration_seconds,
        instance=alert.instance,
        value=alert.value,
        last_value=alert.last_value,
        fired_at=alert.fired_at,
        resolved_at=alert.resolved_at,
        end_reason=alert.end_reason,
        server_id=alert.server_id,
        server_name=server_name,
        group_name=group_name,
    )
    return view, server_group_id
