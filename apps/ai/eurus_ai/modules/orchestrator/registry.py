"""The live turns of this process: admission limits, the busy rule per session, queues, and finished logs kept for
reconnects (decision 0020).

In memory, because the pilot runs one api process and a turn's log only matters while that process holds it. After a
restart, or on another process, a reconnecting client is told to read the stored answer instead (MBD §17.5.7).

The busy rule, per session (one conversation, or one chat on a channel), comes from the turn's policy:
  - reject: a second turn while one runs gets 409 EUR-CHAT-4091 with the running turn's id. The web app shows the
    running answer instead. (The conversation store's own one-answer lock stays the authority once begin is wired.)
  - queue: the second waits behind the first and starts when it ends, first in, first out, at most
    EURUS_ORCHESTRATOR_MAX_QUEUED_PER_SESSION waiting. A person on WhatsApp sending three short messages gets three
    answers in order, not two refusals.
  - none: the surface has no sessions (evaluation); nothing is checked.
Counts are taken when a turn is admitted and given back in the turn task's `finally`, so a crash inside a turn never
leaves a count high.
"""

import time
from collections import OrderedDict, deque
from collections.abc import Callable

from eurus_ai.chassis.errors import Problem, unavailable

from . import errors
from .live import LiveTurn
from .settings import OrchestratorSettings


class TurnRegistry:
    def __init__(self, settings: OrchestratorSettings) -> None:
        self.settings = settings
        self._live: dict[str, LiveTurn] = {}  # running or queued, by turn id
        self._finished: OrderedDict[str, LiveTurn] = OrderedDict()  # ended, oldest first
        self._active: dict[str, str] = {}  # session key -> the turn running in it
        self._queues: dict[str, deque[LiveTurn]] = {}  # session key -> turns waiting behind it
        self._by_key: dict[tuple[str, str, str], str] = {}  # (org, user, idempotency key) -> turn id
        self._per_user: dict[tuple[str, str], int] = {}  # (org, user) -> running turns
        # org -> its turns running or queued here. Every organization shares this process, so one of them must not be
        # able to take every slot (the process limit) and leave the others with 503s.
        self._per_tenant: dict[str, int] = {}
        # org -> its finished turns kept for reconnects, so one busy organization cannot push the others' out.
        self._finished_per_tenant: dict[str, int] = {}
        # Set when the process stops: a session that frees up starts nothing new, its queue is ended instead.
        self.closing = False
        # Called with a queued turn when its session frees up (the front door starts its task).
        self.on_dequeue: Callable[[LiveTurn], None] | None = None

    # ------------------------------------------------------------------ lookups

    def get(self, turn_id: str) -> LiveTurn | None:
        self._prune()
        return self._live.get(turn_id) or self._finished.get(turn_id)

    def by_idempotency_key(self, org_key: str, user_id: str, key: str) -> LiveTurn | None:
        turn_id = self._by_key.get((org_key, user_id, key))
        return self.get(turn_id) if turn_id else None

    def live_count(self) -> int:
        return len(self._live)

    def live_turns(self) -> list[LiveTurn]:
        """Running and queued turns (tests, and shutdown later)."""
        return list(self._live.values())

    # ------------------------------------------------------------------ admission

    def admit(self, turn: LiveTurn) -> bool:
        """Takes the turn in, or raises the refusal. True: start it now. False: it waits in its session's queue."""
        s = self.settings
        if len(self._live) >= s.max_concurrent_turns:
            raise unavailable("This server is answering too many questions right now; try again shortly", 2)
        if self._per_tenant.get(turn.caller.tenant.org_key, 0) >= s.max_turns_per_tenant:
            raise errors.tenant_limit()
        session = turn.request.session_key
        running_here = self._active.get(session) if session is not None and turn.policy.busy != "none" else None
        if running_here is not None:
            if turn.policy.busy == "reject":
                raise errors.busy(running_here)
            queue = self._queues.setdefault(session, deque())
            if len(queue) >= s.max_queued_per_session:
                raise errors.session_queue_full()
            queue.append(turn)
            self._remember(turn)
            return False
        self._start_counting(turn)
        self._remember(turn)
        return True

    def _start_counting(self, turn: LiveTurn) -> None:
        user = (turn.caller.tenant.org_key, turn.caller.user_id)
        # Only surfaces with a person on the other side are capped per user; a system runs as many as the bulkhead lets.
        if turn.policy.audience != "system":
            if self._per_user.get(user, 0) >= self.settings.max_turns_per_user:
                raise errors.user_limit()
            self._per_user[user] = self._per_user.get(user, 0) + 1
            turn.counted_for_user = True  # only a counted turn gives a count back (release)
        session = turn.request.session_key
        if session is not None and turn.policy.busy != "none":
            self._active[session] = turn.turn_id
        turn.state = "running"

    def _remember(self, turn: LiveTurn) -> None:
        self._live[turn.turn_id] = turn
        org = turn.caller.tenant.org_key
        self._per_tenant[org] = self._per_tenant.get(org, 0) + 1
        if turn.request.idempotency_key:
            key = (turn.caller.tenant.org_key, turn.caller.user_id, turn.request.idempotency_key)
            self._by_key[key] = turn.turn_id

    # ------------------------------------------------------------------ the end of a turn

    def release(self, turn: LiveTurn) -> None:
        """The turn has ended (its terminal event is in the log). Gives its counts back, keeps its log for reconnects,
        and starts the next queued turn of its session, if any."""
        if self._live.pop(turn.turn_id, None) is None:
            return
        self._keep_finished(turn)
        self._forget_tenant(turn)
        user = (turn.caller.tenant.org_key, turn.caller.user_id)
        # A queued turn that was cancelled never took a count: giving one back would let its person run one too many.
        if turn.counted_for_user and self._per_user.get(user, 0) > 0:
            turn.counted_for_user = False
            self._per_user[user] -= 1
            if self._per_user[user] == 0:
                del self._per_user[user]
        session = turn.request.session_key
        if session is not None and self._active.get(session) == turn.turn_id:
            del self._active[session]
            self._start_next(session)
        self._prune()

    def withdraw(self, turn: LiveTurn) -> bool:
        """Takes a QUEUED turn out of its queue (it was cancelled before it started). False if it is not waiting."""
        session = turn.request.session_key
        queue = self._queues.get(session) if session is not None else None
        if not queue or turn not in queue:
            return False
        queue.remove(turn)
        if not queue:
            del self._queues[session]
        return True

    def _start_next(self, session: str) -> None:
        queue = self._queues.get(session)
        while queue:
            nxt = queue.popleft()
            if not queue:
                del self._queues[session]
            if self.closing:  # the process is stopping: end the waiting turns honestly instead of starting them
                self._fail_queued(nxt, unavailable("This server is shutting down; try again shortly", 2))
                queue = self._queues.get(session)
                continue
            try:
                self._start_counting(nxt)
            except Problem as problem:  # the per-user cap: this one cannot start now; end it honestly
                self._fail_queued(nxt, problem)
                queue = self._queues.get(session)
                continue
            if self.on_dequeue is not None:
                self.on_dequeue(nxt)
            return

    def _forget_tenant(self, turn: LiveTurn) -> None:
        org = turn.caller.tenant.org_key
        if self._per_tenant.get(org, 0) > 1:
            self._per_tenant[org] -= 1
        else:
            self._per_tenant.pop(org, None)

    def tenant_count(self, org_key: str) -> int:
        return self._per_tenant.get(org_key, 0)

    def _fail_queued(self, turn: LiveTurn, problem: Problem) -> None:
        turn.fail(problem)
        if turn.turn_id in self._live:
            self._forget_tenant(turn)
        if self._live.pop(turn.turn_id, None) is not None:
            self._keep_finished(turn)

    def fail_all_queued(self, problem: Problem) -> None:
        """Shutdown: every waiting turn ends with `problem` and never starts."""
        for session in list(self._queues):
            for turn in self._queues.pop(session):
                self._fail_queued(turn, problem)

    # ------------------------------------------------------------------ keeping finished logs bounded

    def _keep_finished(self, turn: LiveTurn) -> None:
        """Keeps an ended turn for reconnects. An organization over its own share loses its OWN oldest first."""
        org = turn.caller.tenant.org_key
        self._finished[turn.turn_id] = turn
        self._finished_per_tenant[org] = self._finished_per_tenant.get(org, 0) + 1
        if self._finished_per_tenant[org] > self.settings.retained_turns_per_tenant:
            oldest = next(t for t in self._finished.values() if t.caller.tenant.org_key == org)
            self._drop_finished(oldest)

    def _drop_finished(self, turn: LiveTurn) -> None:
        del self._finished[turn.turn_id]
        org = turn.caller.tenant.org_key
        if self._finished_per_tenant.get(org, 0) > 1:
            self._finished_per_tenant[org] -= 1
        else:
            self._finished_per_tenant.pop(org, None)
        self._forget_key(turn)

    def _prune(self) -> None:
        ttl = self.settings.sse_resume_ttl_s
        now = time.monotonic()
        while self._finished:
            turn = next(iter(self._finished.values()))
            expired = turn.finished_at is not None and now - turn.finished_at > ttl
            if not expired and len(self._finished) <= self.settings.retained_turns:
                break
            self._drop_finished(turn)

    def _forget_key(self, turn: LiveTurn) -> None:
        if turn.request.idempotency_key:
            key = (turn.caller.tenant.org_key, turn.caller.user_id, turn.request.idempotency_key)
            if self._by_key.get(key) == turn.turn_id:
                del self._by_key[key]
