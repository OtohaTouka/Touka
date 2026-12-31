"""Human-owned schedule management through the fixed Heartbeat service origin.

Who scheduled what is in our own book (``schedule_book``, ADR-0400), never in what the
browser or Heartbeat says. Every change goes into the book first and to Heartbeat second,
so whatever happens in between, a schedule stops and asks instead of running for someone else.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Callable, Collection, Sequence
from typing import Any, Final
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from pydantic import TypeAdapter, ValidationError

from src.core.exceptions import ErrorCode, ToukaException
from src.models.heartbeat_schedule import HeartbeatSchedule, schedules_revision
from src.models.schedule_view import ScheduleView
from src.services import restored_schedules, schedule_book

logger = logging.getLogger(__name__)

_SCHEDULES = TypeAdapter(list[HeartbeatSchedule])
_OUTBOUND_TIMEOUT_SECONDS = 10.0
# The shipped Heartbeat address is its trigger URL (docker-compose*.yml and
# .env.example write ``http://touka-heartbeat:8082/trigger``). Schedules live on
# the same root, so that one path maps to its host. Any other path is refused:
# the service secret must not reach another service under a path on that host.
_HEARTBEAT_TRIGGER_PATH = "/trigger"
_ACCEPTED_ADDRESS_PATHS = frozenset({"", "/", _HEARTBEAT_TRIGGER_PATH})
# delete_for_agent: extra attempts beyond the matches first seen, for revision
# conflicts with concurrent edits (ADR-0326). Used up with matches left → unknown.
DELETE_RETRY_ALLOWANCE = 5
_DELETE_RETRY_CODES = frozenset(
    {ErrorCode.HEARTBEAT_REVISION_CONFLICT, ErrorCode.HEARTBEAT_SCHEDULE_NOT_FOUND}
)
# Heartbeat will never take these; anything else is worth trying again later.
_NEVER_TAKEN = frozenset({ErrorCode.HEARTBEAT_SCHEDULE_INVALID, ErrorCode.HEARTBEAT_ONCE_IN_PAST})
_SAFE_PHASES = frozenset(
    {
        "read",
        "read_before_write",
        "inspect_entry",
        "decode",
        "validate",
        "encode",
        "temp_create",
        "write",
        "flush",
        "file_fsync",
        "temp_close",
        "replace",
        "directory_fsync",
        "plan",
        "engine",
        "startup",
        "compensation",
        "revision",
        "request_validation",
    }
)
_SAFE_STATES = frozenset({"OLD", "NEW", "CURRENT", "UNKNOWN", "PAUSED", "STOPPED"})
# Ours to say, never the browser's: dropped before a schedule is saved.
_NOT_THE_BROWSERS: Final = {"person_id", "origin", "content_by", "commands", "commands_by"} | (
    set(ScheduleView.model_fields) - set(HeartbeatSchedule.model_fields)
)
ONE_CHANGE_AT_A_TIME = asyncio.Lock()


class HeartbeatScheduleBridge:
    """Translate human authority to one service request without exposing its key."""

    def __init__(
        self, origin: str | None, token: str, can_manage: Callable[[str], bool], person_id: str = ""
    ) -> None:
        self.token = token.strip()
        self.can_manage = can_manage
        self.person_id = person_id
        try:
            parsed = urlsplit(origin or "")
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or parsed.path not in _ACCEPTED_ADDRESS_PATHS
            ):
                raise ToukaException(ErrorCode.HEARTBEAT_UPSTREAM_FAILED)
            _ = parsed.port  # Property access validates a supplied port.
        except ValueError:
            raise ToukaException(ErrorCode.HEARTBEAT_UPSTREAM_FAILED) from None
        self.origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))

    async def _request(
        self,
        method: str,
        path: str = "/v1/schedules",
        *,
        revision: str | None = None,
        body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        if not self.token:
            raise ToukaException(ErrorCode.HEARTBEAT_SHARED_CREDENTIAL_NOT_READY)
        headers = {"Authorization": f"Bearer {self.token}"}
        if revision is not None:
            headers["If-Match"] = revision
        try:
            async with asyncio.timeout(_OUTBOUND_TIMEOUT_SECONDS):
                async with httpx.AsyncClient(
                    timeout=_OUTBOUND_TIMEOUT_SECONDS, follow_redirects=False
                ) as client:
                    response = await client.request(
                        method, self.origin + path, headers=headers, json=body
                    )
        except (TimeoutError, httpx.HTTPError):
            code = (
                ErrorCode.HEARTBEAT_UPSTREAM_FAILED
                if method == "GET"
                else ErrorCode.HEARTBEAT_OUTCOME_UNKNOWN
            )
            raise ToukaException(code) from None
        if not 200 <= response.status_code < 300:
            self._raise_upstream_failure(response)
        return response

    @staticmethod
    def _raise_upstream_failure(response: httpx.Response) -> None:
        if response.status_code in {401, 403}:
            raise ToukaException(ErrorCode.HEARTBEAT_UPSTREAM_FAILED)
        try:
            detail = response.json().get("detail", {})
            code = detail.get("code")
            if not isinstance(code, str) or not code.startswith("HEARTBEAT_"):
                raise ToukaException(ErrorCode.HEARTBEAT_UPSTREAM_FAILED)
            selected = ErrorCode[code]
            safe: dict[str, Any] = {}
            if detail.get("phase") in _SAFE_PHASES:
                safe["phase"] = detail["phase"]
            if detail.get("committed") is None or isinstance(detail.get("committed"), bool):
                safe["committed"] = detail.get("committed")
            for name in ("persisted", "engine"):
                if detail.get(name) in _SAFE_STATES:
                    safe[name] = detail[name]
            if detail.get("durability") in {
                "CONFIRMED",
                "NOT_CONFIRMED",
                "DIRECTORY_FSYNC_UNSUPPORTED",
            }:
                safe["durability"] = detail["durability"]
        except (ValueError, KeyError, AttributeError, TypeError):
            raise ToukaException(ErrorCode.HEARTBEAT_UPSTREAM_FAILED) from None
        raise ToukaException(selected, **safe)

    async def _read(self) -> tuple[list[HeartbeatSchedule], str]:
        response = await self._request("GET")
        try:
            body = response.json()
            schedules = _SCHEDULES.validate_python(body)
            identifiers = [schedule.id for schedule in schedules]
            if any(not identifier for identifier in identifiers) or len(set(identifiers)) != len(
                identifiers
            ):
                raise ToukaException(ErrorCode.HEARTBEAT_UPSTREAM_FAILED)
            revision = response.headers.get("ETag")
            if revision != schedules_revision(body):
                raise ToukaException(ErrorCode.HEARTBEAT_UPSTREAM_FAILED)
        except (ValueError, TypeError, ValidationError):
            raise ToukaException(ErrorCode.HEARTBEAT_UPSTREAM_FAILED) from None
        return schedules, revision

    async def known(self) -> tuple[list[HeartbeatSchedule], str]:
        """Read every schedule; the first time after the update, note the ones already there."""
        schedules, revision = await self._read()
        await schedule_book.copy_once(schedules)
        return schedules, revision

    async def list(self) -> tuple[list[ScheduleView], str]:
        """Filter the validated service list by current human ownership.

        What a restore left waiting goes back to Heartbeat first (ADR-0150). Never call this
        while holding ``ONE_CHANGE_AT_A_TIME``.
        """
        schedules, revision = await self.known()
        if restored_schedules.waiting():
            async with ONE_CHANGE_AT_A_TIME:
                try:
                    await self._bring_back()
                except Exception as exc:  # whatever it is, the page still opens
                    why = exc.code.name if isinstance(exc, ToukaException) else type(exc).__name__
                    logger.warning("Restored schedules are still waiting (%s).", why)
            schedules, revision = await self.known()
        mine = [schedule for schedule in schedules if self.can_manage(schedule.agent_id)]
        return await schedule_book.views(mine, self.person_id), revision

    async def _bring_back(self) -> None:
        """Give Heartbeat every restored schedule it does not have, whoever opened the page.

        ``known`` comes before each one: what was there before the update is noted first, so
        these are not taken for that, and none runs until someone confirms it. An older
        Heartbeat does not say which schedule it wakes for, so we could not stop them there.
        """
        rows = restored_schedules.waiting()
        if rows and not await self._knows_weekdays():
            logger.warning("Heartbeat is too old for the restored schedules; they are waiting.")
            return
        while rows:
            schedules, revision = await self.known()
            if rows[0].get("id") not in [one.id for one in schedules]:
                await self._add_unconfirmed(rows[0], revision)
            del rows[0]
            restored_schedules.keep(rows)  # after each: one deleted since must not return

    async def _add_unconfirmed(self, row: dict[str, Any], revision: str) -> None:
        """Save one under nobody's name; what cannot come back is left out and noted.

        Only what is wrong with the schedule itself counts. Other trouble (a busy database, a
        lost connection) is raised, so that it keeps waiting.
        """
        why = None
        try:
            one = HeartbeatSchedule.model_validate(row)
            body = one.model_dump(exclude_unset=True, exclude=_NOT_THE_BROWSERS)
            json.dumps(body, ensure_ascii=False, allow_nan=False).encode()  # can it be sent
        except (RecursionError, ValueError):
            logger.warning("A restored schedule was not brought back: it is not valid.")
            return
        if not (one.id and one.agent_id):
            why = "it has no id or no soul"
        elif restored_schedules.soul_is_gone(one.agent_id):
            why = "its soul is gone"
        else:
            await schedule_book.put_back(one.id, None)
            try:
                await self._request("POST", revision=revision, body=body)
            except ToukaException as exc:
                if exc.code not in _NEVER_TAKEN:
                    raise
                why = exc.code.name
        if why:
            logger.warning("A restored schedule was not brought back: %s.", why)

    @staticmethod
    def _require_revision(revision: str | None) -> str:
        if not revision:
            raise ToukaException(ErrorCode.HEARTBEAT_REVISION_REQUIRED)
        return revision

    async def _require_weekdays(self, saved: HeartbeatSchedule) -> None:
        """Refuse a running weekday schedule unless Heartbeat says it knows weekdays.

        An older Heartbeat ignores the days and would run every day. Stopping is never refused.
        """
        on_weekdays = saved.active and saved.mode == "daily" and saved.weekdays
        if on_weekdays and not await self._knows_weekdays():
            raise ToukaException(ErrorCode.HEARTBEAT_WEEKDAYS_UNSUPPORTED)

    async def _knows_weekdays(self) -> bool:
        response = await self._request("GET", "/status")
        try:
            return response.json().get("knows_weekdays") is True
        except (ValueError, AttributeError):
            return False

    @staticmethod
    def _merge(
        schedule: HeartbeatSchedule, existing: HeartbeatSchedule | None
    ) -> tuple[HeartbeatSchedule, dict[str, Any]]:
        """Return the schedule as Heartbeat will have it, and what to send for that."""
        sent = schedule.model_dump(exclude_unset=True, exclude=_NOT_THE_BROWSERS)
        sent["id"] = schedule.id or uuid.uuid4().hex
        before = existing or HeartbeatSchedule(agent_id=schedule.agent_id)
        try:
            saved = HeartbeatSchedule.model_validate({**before.model_dump(), **sent})
        except ValidationError:
            raise ToukaException(ErrorCode.HEARTBEAT_SCHEDULE_INVALID) from None
        if saved.wake_prompt().startswith(schedule_book.PLACEHOLDER):
            raise ToukaException(ErrorCode.HEARTBEAT_SCHEDULE_INVALID)
        return saved, sent

    async def _change(
        self, one: HeartbeatSchedule, revision: str, *, stop: bool, body: dict[str, Any] | None
    ) -> httpx.Response:
        """Change our own book first, then Heartbeat (no ``body`` deletes)."""
        method, path = ("POST", "/v1/schedules") if body else ("DELETE", _schedule_path(one.id))
        before = await schedule_book.begin(one, self.person_id, stop=stop)
        try:
            return await self._request(method, path, revision=revision, body=body)
        except ToukaException as exc:
            # Only what Heartbeat says for certain; after a timeout it may have saved it.
            if exc.detail.get("committed") is False or exc.detail.get("persisted") == "OLD":
                await schedule_book.put_back(str(one.id), before)
            raise

    async def upsert(self, schedule: HeartbeatSchedule, revision: str | None) -> HeartbeatSchedule:
        """Authorize old and new owners, then mutate once with the exact revision.

        Whoever saves becomes the one it runs for, unless all they did was turn it off.
        """
        expected = self._require_revision(revision)
        async with ONE_CHANGE_AT_A_TIME:
            schedules, current = await self.known()
            existing = next((item for item in schedules if item.id == schedule.id), None)
            if existing is not None and not self.can_manage(existing.agent_id):
                raise ToukaException(ErrorCode.HEARTBEAT_SCHEDULE_NOT_FOUND)
            if not self.can_manage(schedule.agent_id):
                raise ToukaException(ErrorCode.HEARTBEAT_UNAUTHORIZED_AGENT)
            if expected != current:
                raise ToukaException(ErrorCode.HEARTBEAT_REVISION_CONFLICT)
            saved, sent = self._merge(schedule, existing)
            await self._require_weekdays(saved)
            turned_off = existing is not None and existing.active and not saved.active
            stop = turned_off and saved == existing.model_copy(update={"active": False})
            response = await self._change(saved, expected, stop=stop, body=sent)
            try:
                result = HeartbeatSchedule.model_validate(response.json())
            except (ValueError, ValidationError):
                raise ToukaException(ErrorCode.HEARTBEAT_OUTCOME_UNKNOWN) from None
            await schedule_book.settle(str(saved.id), active=saved.active)
            return result

    async def _visible(
        self, identifiers: Collection[str], expected: str
    ) -> Sequence[HeartbeatSchedule]:
        """Return these schedules if every one is visible and the list is still the same."""
        schedules, current = await self.known()
        found = [i for i in schedules if i.id in identifiers and self.can_manage(i.agent_id)]
        if len(found) != len(set(identifiers)):
            raise ToukaException(ErrorCode.HEARTBEAT_SCHEDULE_NOT_FOUND)
        if expected != current:
            raise ToukaException(ErrorCode.HEARTBEAT_REVISION_CONFLICT)
        return found

    async def confirm(self, identifiers: Collection[str], revision: str | None) -> None:
        """Put schedules this person has looked at under their name, all or none."""
        expected = self._require_revision(revision)
        async with ONE_CHANGE_AT_A_TIME:
            found = await self._visible(identifiers, expected)
            await schedule_book.confirm([*found], self.person_id)

    async def delete(self, identifier: str, revision: str | None) -> None:
        """Delete only a currently visible identifier with a matching revision."""
        expected = self._require_revision(revision)
        async with ONE_CHANGE_AT_A_TIME:
            (existing,) = await self._visible([identifier], expected)
            await self._change(existing, expected, stop=True, body=None)
            await schedule_book.put_back(identifier, None)

    async def delete_for_agent(self, spellings: tuple[str, ...]) -> int:
        """Delete every schedule whose agent is one of ``spellings``; return how many."""
        return await self._delete_every(lambda one: one.agent_id in spellings)

    async def delete_ids(self, identifiers: set[str]) -> int:
        """Delete these schedules; return how many were still there."""
        return await self._delete_every(lambda one: one.id in identifiers)

    async def _delete_every(self, wanted: Callable[[HeartbeatSchedule], bool]) -> int:
        """Delete every schedule that is ``wanted``; return how many.

        Read, delete the first match with that revision, read again. A revision
        conflict or a schedule already gone just means reading again. After the
        matches first seen plus ``DELETE_RETRY_ALLOWANCE`` attempts with matches
        left, the outcome is unknown. Only agents ``can_manage`` allows are touched.
        """

        def matches(items: list[HeartbeatSchedule]) -> list[HeartbeatSchedule]:
            return [i for i in items if wanted(i) and self.can_manage(i.agent_id)]

        schedules, revision = await self._read()
        removed = 0
        for _attempt in range(len(matches(schedules)) + DELETE_RETRY_ALLOWANCE):
            found = matches(schedules)
            if not found:
                return removed
            try:
                await self._request("DELETE", _schedule_path(found[0].id), revision=revision)
                removed += 1
            except ToukaException as exc:
                if exc.code not in _DELETE_RETRY_CODES:
                    raise
            schedules, revision = await self._read()
        if matches(schedules):
            raise ToukaException(ErrorCode.HEARTBEAT_OUTCOME_UNKNOWN)
        return removed


def _schedule_path(identifier: str) -> str:
    escaped = quote(identifier, safe="").replace(".", "%2E")
    return f"/v1/schedules/{escaped}"
