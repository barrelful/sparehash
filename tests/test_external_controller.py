# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors

import sys
from dataclasses import replace

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from sparehash.controller import Controller
from sparehash.controller_io import Action, Ports
from sparehash.external_policy import Decision, Poll, Result
from sparehash.ipc import Command, Verb
from sparehash.lifecycle_lease import LeaseStore
from sparehash.state import EXTERNAL_BLOCKER
from tests.controller_fixtures import ROOT, ControllerFixture
from tests.test_external_policy import POLICY

POLICIES = (POLICY, replace(POLICY, name="io"))
NAMES = tuple(item.name for item in POLICIES)
CLEAR = Result(Decision.CLEAR, "policy permits mining")
DENY = Result(Decision.BLOCKED, "policy denied mining")
UNKNOWN = Result(Decision.UNKNOWN, "HTTP request failed")


class Harness(ControllerFixture):
    __test__ = False

    def __init__(self):
        super().__init__()
        self.boottime = 0.0
        self.native = False
        self.busy: dict[str, Poll] = {}
        self.history: list[Poll] = []
        self.rejected: list[str] = []
        self.restart()

    def restart(self, policies=POLICIES):
        self.c.shutdown()
        self.busy.clear()
        self.c = Controller(self.state, Ports(self.io, self.io, self.io, self.io.clock),
                            lease_store=LeaseStore(self.path.with_name("lease.json")),
                            external_policies=policies, poll_external=self.request_external,
                            external_clock=lambda: self.boottime)
        self.c.start()
        self.native_sample()
        self.c.tick()

    def native_sample(self):
        self.fresh(replace(self.snapshot(), thermal=self.native))

    def request_external(self, poll):
        if poll.policy in self.busy:
            self.rejected.append(poll.policy)
            return False
        self.busy[poll.policy] = poll
        self.history.append(poll)
        return True

    def deliver(self, name, result):
        poll = self.busy.pop(name)
        self.c.external_result(poll, result)
        return poll

    def permit_start(self):
        for name in NAMES:
            self.deliver(name, CLEAR)
        assert self.c.pending.action is Action.STOP
        self.finish()
        assert self.c.pending.action is Action.START
        assert self.c.authorize(consume=False)


@pytest.mark.parametrize("stage", ["queued", "authorized", "running"])
@pytest.mark.parametrize("unsafe", ["denial", "expiry"])
def test_unsafe_lease_revokes_queued_authorized_and_running_start(stage, unsafe):
    h = Harness()
    try:
        for name in NAMES:
            h.deliver(name, CLEAR)
        h.finish()
        assert h.c.pending.action is Action.START
        if stage != "queued":
            assert h.c.authorize()
        if stage == "running":
            h.finish()
            assert h.c.running
        prior = h.c.generation
        if unsafe == "expiry":
            h.boottime = 12
            # Only the suspend-aware clock advances. ExecCondition must still deny.
            assert not h.c.authorize()
        else:
            h.boottime = 5
            h.c.tick()
            h.deliver("memory", DENY)
        assert h.c.generation > prior
        assert not h.c.launch_permitted
        assert h.c.pending.action is Action.STOP
        h.finish()
        assert h.c.empty and not h.c.running
    finally:
        h.doCleanups()


def test_two_policies_and_native_blocker_remain_independent():
    h = Harness()
    try:
        h.deliver("memory", CLEAR)
        assert EXTERNAL_BLOCKER in h.state.active()
        h.native = True
        h.c.safety("thermal", True)
        h.native_sample()
        h.deliver("io", CLEAR)
        assert set(h.state.active()) == {"thermal"}
        h.finish()
        assert not h.c.authorize()
        h.native = False
        h.c.safety("thermal", False)
        h.native_sample()
        h.finish()
        assert h.c.authorize()
    finally:
        h.doCleanups()


def test_timeout_late_duplicate_out_of_order_and_restart():
    h = Harness()
    try:
        initial = h.busy["memory"]
        h.boottime = 1
        h.deliver("memory", CLEAR)
        assert h.c.external_status()["memory"]["reason"] == "request timed out"
        h.boottime = 5
        h.c.tick()
        h.c.external_result(initial, CLEAR)
        assert h.c.external_status()["memory"]["state"] == "UNKNOWN"
        current = h.deliver("memory", DENY)
        h.c.external_result(current, CLEAR)
        assert h.c.external_status()["memory"]["state"] == "BLOCKED"
        restart_stale = h.busy["io"]
        h.restart()
        h.c.external_result(restart_stale, CLEAR)
        status = h.c.handle(Command(Verb.STATUS), ROOT)
        assert set(status["external_policies"]) == set(NAMES)
        assert all(item["state"] == "UNKNOWN" for item in status["external_policies"].values())
        assert not h.c.authorize()
    finally:
        h.doCleanups()


def test_repeated_clear_renews_without_lifecycle_churn_and_worker_hang_is_bounded():
    h = Harness()
    try:
        h.permit_start()
        h.finish()
        prior = h.c.generation
        jobs = h.io.jobs[:]
        h.boottime = 5
        h.c.tick()
        for name in NAMES:
            h.deliver(name, CLEAR)
        assert h.c.generation == prior and h.io.jobs == jobs
        h.boottime = 10
        h.c.tick()
        never_returns = h.busy["memory"]
        for instant in [11, 12, 15, 20, 25]:
            h.boottime = instant
            h.c.tick()
            assert not h.c.authorize()
            assert h.busy["memory"] is never_returns
        assert len(h.busy) == 2
        assert h.c.pending.action is Action.STOP
    finally:
        h.doCleanups()


def test_restart_to_load_changed_query_discards_old_authorization():
    h = Harness()
    try:
        h.permit_start()
        h.finish()
        h.boottime = 5
        h.c.tick()
        old_query = h.busy["memory"]
        h.restart((replace(POLICY, query="new_memory_policy"), POLICIES[1]))
        h.c.external_result(old_query, CLEAR)
        assert h.c.external_status()["memory"]["state"] == "UNKNOWN"
        assert EXTERNAL_BLOCKER in h.state.active()
        assert not h.c.authorize()
    finally:
        h.doCleanups()


def test_disabled_mode_has_no_policy_status_or_poll(monkeypatch):
    monkeypatch.setitem(sys.modules, "urllib3", None)
    h = ControllerFixture()
    try:
        h.running()
        assert h.c.running and h.c.authorize()
        assert "external_policies" not in h.c.handle(Command(Verb.STATUS), ROOT)
    finally:
        h.doCleanups()


class ExternalAuthorizationMachine(RuleBasedStateMachine):
    """Lease model based only on externally visible requests and injected events."""

    def __init__(self):
        super().__init__()
        self.h = Harness()
        self.leases: dict[str, float] = {}
        self.requests = dict(self.h.busy)
        self.paused = False
        self.shutdown = False

    def teardown(self):
        self.h.doCleanups()

    def expire(self):
        for name in NAMES:
            lease_elapsed = self.leases.get(name, float("inf")) <= self.h.boottime
            request = self.requests.get(name)
            if lease_elapsed or (request is not None and request.deadline <= self.h.boottime):
                self.requests.pop(name, None)
                self.leases.pop(name, None)

    @precondition(lambda self: not self.shutdown)
    @rule(seconds=st.sampled_from([0, 0.5, 1, 4.5, 5, 12, 31]))
    def time_passes(self, seconds):
        prior = len(self.h.history)
        self.h.rejected.clear()
        self.h.boottime += seconds
        self.h.io.now += min(seconds, 1)
        self.expire()
        self.h.native_sample()
        self.h.c.tick()
        self.requests.update((poll.policy, poll) for poll in self.h.history[prior:])
        for name in self.h.rejected:
            self.requests.pop(name, None)
            self.leases.pop(name, None)

    @precondition(lambda self: bool(self.h.history))
    @rule(index=st.integers(min_value=0, max_value=30), outcome=st.sampled_from((CLEAR, DENY, UNKNOWN)))
    def receive(self, index, outcome):
        poll = self.h.history[index % len(self.h.history)]
        if self.h.busy.get(poll.policy) is poll:
            del self.h.busy[poll.policy]
        if self.requests.get(poll.policy) is poll:
            del self.requests[poll.policy]
            if outcome is CLEAR and not self.shutdown:
                self.leases[poll.policy] = poll.requested_at + POLICY.max_lease_seconds
            else:
                self.leases.pop(poll.policy, None)
        self.h.c.external_result(poll, outcome)

    @precondition(lambda self: not self.shutdown)
    @rule(blocked=st.booleans())
    def native(self, blocked):
        self.h.native = blocked
        self.h.c.safety("thermal", blocked)
        self.h.native_sample()

    @precondition(lambda self: not self.shutdown)
    @rule(paused=st.booleans())
    def manual(self, paused):
        self.paused = paused
        self.h.command(Verb.PAUSE if paused else Verb.RESUME)

    @rule()
    def restart(self):
        self.h.restart()
        self.leases.clear()
        self.requests = dict(self.h.busy)
        self.shutdown = False

    @precondition(lambda self: not self.shutdown)
    @rule()
    def stop(self):
        self.h.c.shutdown()
        self.leases.clear()
        self.requests.clear()
        self.shutdown = True

    @precondition(lambda self: self.h.c.pending is not None)
    @rule()
    def job_completes(self):
        if self.h.c.pending.action == Action.START:
            self.check_safety()
        self.h.finish()

    @invariant()
    def check_safety(self):
        flags = self.h.c.external_status()
        for name in NAMES:
            assert (flags[name]["state"] == "CLEAR") == (name in self.leases)
        assert len(self.h.busy) <= len(NAMES)
        if self.shutdown or self.paused or self.h.native or set(self.leases) != set(NAMES):
            assert not self.h.c.authorize(consume=False)
            assert self.h.c.pending is None or self.h.c.pending.action == Action.STOP
            if not self.h.c.empty and self.h.c.pending is None:
                # The existing STOP flow has a bounded retry delay and budget.
                assert self.h.c.failures >= 3 or self.h.c.retry_at > self.h.io.now


TestExternalAuthorization = ExternalAuthorizationMachine.TestCase
TestExternalAuthorization.settings = settings(max_examples=100, stateful_step_count=50)
