"""
Tests for backend/app/services/action_run_store.py (Phase 2, Item 3 — the
in-process live-run store: start/apply/finalize lifecycle, the abandonment
sweep, and reconnect support via `get`).

Uses the real `db`/`test_user` fixtures (conftest.py) since finalize()
does real persistence (ActionRun rows, XP, achievements) — these are
integration tests, not pure-function tests like test_verb_engine.py.
"""
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.models.action_run import ActionRun
from app.models.scenario import Scenario
from app.models.technique_encounter import TechniqueEncounter
from app.models.user import User
from app.services import action_engine
from app.services.action_run_store import ActionRunStore, CAP_SECONDS_BY_MODE, SWEEP_GRACE_SECONDS

pytestmark = pytest.mark.asyncio

# A short final-stage trigger (+2m = 120s) so a legitimate, fast play
# sequence (isolate the target, then let a few cheap verbs burn clock time
# up to the trigger) can naturally conclude the run well inside
# xp_service's speed_demon threshold (<=300s) — see
# test_finalize_unlocks_perfect_analyst_and_speed_demon_on_a_realistic_fast_win.
_FAST_DECISION_TREE = [
    {"id": "gate-001", "trigger_timestamp": "+2m", "mitre_technique": "T1078",
     "context_summary": "Suspicious VPN activity.", "options": [], "correct_index": 0,
     "consequence_if_wrong": "Missed.", "rationale": "Correlate anomalies.", "nist_control_ref": "DE.AE-2"},
]


@pytest.fixture
async def fast_scenario(db):
    scenario = Scenario(
        title="Fast Test Scenario",
        source_type="manual",
        source_reference="TEST-FAST-001",
        difficulty="practitioner",
        industry_vertical="energy",
        status="approved",
        decision_tree=_FAST_DECISION_TREE,
        # Pinned to 1.0 (no compression) — the "+2m" trigger above is chosen
        # as literal seconds against this file's own store/finalize timing
        # assertions, not to exercise action_engine's compression scaling
        # (covered separately by test_action_engine.py). Scenario.
        # compression_ratio defaults to 8.0 at the DB level, which would
        # otherwise compress +2m to 15s and fire the gate far earlier than
        # these tests assume.
        compression_ratio=1.0,
        alert_sequence=[],
    )
    db.add(scenario)
    await db.flush()
    return scenario


# A teaser-cap-appropriate variant of _FAST_DECISION_TREE: teaser mode caps
# runs at 90s (CAP_SECONDS_BY_MODE["teaser"]), so _FAST_DECISION_TREE's
# +2m/120s gate can never fire before a teaser run is force-ended by the
# cap. +75s falls inside the second scan_network step's window (45s, 90s]
# — reached via the same "burn clock with scan_network" pattern as
# _play_until_over — and clears the 90s cap boundary with room to spare.
_FAST_TEASER_DECISION_TREE = [
    {"id": "gate-001", "trigger_timestamp": "+75s", "mitre_technique": "T1078",
     "context_summary": "Suspicious VPN activity.", "options": [], "correct_index": 0,
     "consequence_if_wrong": "Missed.", "rationale": "Correlate anomalies.", "nist_control_ref": "DE.AE-2"},
]


@pytest.fixture
async def fast_teaser_scenario(db):
    scenario = Scenario(
        title="Fast Teaser Test Scenario",
        source_type="manual",
        source_reference="TEST-FAST-TEASER-001",
        difficulty="practitioner",
        industry_vertical="energy",
        status="approved",
        decision_tree=_FAST_TEASER_DECISION_TREE,
        compression_ratio=1.0,
        alert_sequence=[],
    )
    db.add(scenario)
    await db.flush()
    return scenario


@pytest.fixture
def store():
    return ActionRunStore()


def _new_run_id() -> str:
    return str(uuid.uuid4())


async def test_start_run_and_get_round_trip(store, fast_scenario, test_user):
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    run_id = _new_run_id()

    live = await store.start_run(run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)
    assert live.run_state.elapsed_seconds == 0

    fetched = await store.get(run_id)
    assert fetched is live


async def test_get_returns_none_for_unknown_run_id(store):
    assert await store.get("not-a-real-run-id") is None


async def test_apply_verb_updates_the_stored_run_state_reconnect_sees_latest(store, fast_scenario, test_user):
    """This IS the reconnect guarantee: a second `get()` (simulating a
    fresh WS connection resuming an existing run_id) must see whatever the
    first connection already did, not a stale/fresh copy."""
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    run_id = _new_run_id()
    await store.start_run(run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)

    result, is_over = await store.apply_verb(run_id, "scan_network", None)
    assert result.error is None
    assert is_over is False

    resumed = await store.get(run_id)
    assert resumed.run_state.elapsed_seconds == 45  # scan_network cost


async def test_apply_verb_raises_for_unknown_run_id(store):
    with pytest.raises(KeyError):
        await store.apply_verb("not-a-real-run-id", "scan_network", None)


async def test_finalize_persists_action_run_and_evicts_from_store(db, store, fast_scenario, test_user):
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    run_id = _new_run_id()
    await store.start_run(run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)
    await store.apply_verb(run_id, "scan_network", None)

    summary = await store.finalize(db, run_id)
    assert summary is not None
    assert summary["outcome"] in (
        "contained", "contained_at_cost", "overreacted", "breached_spread_limited", "breached",
    )
    # The persisted row's id is deliberately the SAME as run_id (not an
    # independently-generated uuid4) — see finalize()'s ActionRun(id=...)
    # comment for why: a caller must be able to trust the id POST
    # /action-runs handed them up front, not discover a second "real" id
    # only via the run.end WS event.
    assert summary["action_run_id"] == run_id

    assert await store.get(run_id) is None  # evicted

    result = await db.execute(select(ActionRun).where(ActionRun.id == summary["action_run_id"]))
    row = result.scalar_one()
    assert row.user_id == test_user["user"].id
    assert row.scenario_id == fast_scenario.id
    assert row.duration_seconds == 45
    assert row.mode == "scenario"
    # Frozen at finalize so a later public GET never has to replay this
    # row's seed. Must not carry revealed_iocs (raw_log) or the seed.
    assert isinstance(row.public_snapshot, dict)
    assert set(row.public_snapshot.keys()) == {"hosts", "edges", "techniques_encountered"}
    assert "revealed_iocs" not in row.public_snapshot
    assert "seed" not in row.public_snapshot
    assert row.share_token is None  # minted lazily, not at finalize


async def test_finalize_returns_none_for_an_already_finalized_run(db, store, fast_scenario, test_user):
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    run_id = _new_run_id()
    await store.start_run(run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)

    first = await store.finalize(db, run_id)
    assert first is not None
    second = await store.finalize(db, run_id)
    assert second is None


async def test_finalize_skips_xp_and_achievements_for_a_teaser_mode_run_with_no_user(db, store, fast_scenario):
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    run_id = _new_run_id()
    await store.start_run(run_id, None, fast_scenario.id, "teaser", compiled)

    summary = await store.finalize(db, run_id)
    assert summary["xp_awarded"] == 0
    assert summary["new_achievements"] == []

    result = await db.execute(select(ActionRun).where(ActionRun.id == summary["action_run_id"]))
    row = result.scalar_one()
    assert row.user_id is None


async def test_finalize_unlocks_perfect_analyst_and_speed_demon_on_a_realistic_fast_win(db, store, fast_scenario, test_user):
    """The point of this test: play a REALISTIC sequence through the store
    (isolate the real attack-path target, then let a couple of cheap verbs
    burn clock time up to the final stage's trigger — exactly how a human
    player would actually finish this scenario fast and clean) and confirm
    xp_service.check_scenario_achievements — which has no other caller in
    the backend — actually unlocks perfect_analyst and speed_demon from
    that play, rather than asserting it in the abstract."""
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    final_stage = next(s for s in compiled.stages if s.is_final)
    target_host_id = final_stage.compromises_host_ids[0]

    run_id = _new_run_id()
    await store.start_run(run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)

    result, is_over = await store.apply_verb(run_id, "isolate", target_host_id)
    assert result.error is None
    assert result.delta["on_attack_path"] is True  # a correct call, not a lucky guess

    # Burn clock time with clean (no-target, no-penalty) verbs until the
    # attacker's scheduled detonation moment has passed — naturally
    # concluding the run, exactly like real play.
    while not is_over:
        result, is_over = await store.apply_verb(run_id, "scan_network", None)
        assert result.error is None

    live = await store.get(run_id)
    assert live.run_state.elapsed_seconds <= 300, "test scenario must stay realistic/fast — under the speed_demon threshold"

    summary = await store.finalize(db, run_id)
    assert summary["outcome"] == "contained"
    assert summary["score_breakdown"]["score_pct"] == 100.0
    assert "perfect_analyst" in summary["new_achievements"]
    assert "speed_demon" in summary["new_achievements"]
    assert summary["xp_awarded"] > 0

    await db.refresh(test_user["user"])
    assert test_user["user"].xp_total > 0


async def test_sweep_expired_force_finalizes_abandoned_runs_as_breached(db, store, fast_scenario, test_user):
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    run_id = _new_run_id()
    live = await store.start_run(run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)

    # Backdate real_started_at past cap+grace — simulating a run abandoned
    # a long time ago (a real client would never actually wait this long;
    # this directly exercises the sweep's own time math).
    overdue = CAP_SECONDS_BY_MODE["scenario"] + SWEEP_GRACE_SECONDS + 5
    live.real_started_at = datetime.utcnow() - timedelta(seconds=overdue)

    finalized = await store.sweep_expired(db)
    finalized_ids = [run_id for run_id, _summary in finalized]
    assert run_id in finalized_ids
    assert await store.get(run_id) is None

    result = await db.execute(select(ActionRun).where(ActionRun.user_id == test_user["user"].id))
    row = result.scalar_one()
    assert row.outcome == "breached"  # forced, regardless of what determine_outcome would've said

    summary = dict(finalized)[run_id]
    assert summary["outcome"] == "breached"
    assert summary["action_run_id"] == row.id


async def test_sweep_expired_leaves_fresh_runs_alone(db, store, fast_scenario, test_user):
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    run_id = _new_run_id()
    await store.start_run(run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)

    finalized = await store.sweep_expired(db)
    finalized_ids = [run_id for run_id, _summary in finalized]
    assert run_id not in finalized_ids
    assert await store.get(run_id) is not None


async def test_finalize_awards_zero_xp_and_no_achievements_for_an_overreacted_run(db, store, fast_scenario, test_user):
    """Proportionate Response's core acceptance case, at the store/finalize
    layer where XP is actually gated (not just verb_engine.determine_outcome
    in isolation): a player who isolates the real final target AND every
    other revealed host — the "scan once, isolate everything" exploit —
    must land on `overreacted` and get ZERO XP, zero achievements, even
    though the final target genuinely was stopped. seed=1 against
    fast_scenario compiles 13 hosts with only the final stage's target
    (host-9) on the attack path (confirmed by direct inspection), so
    isolating all 13 hosts isolates 12 of 12 available decoys — 100%
    coverage, well past the 60% egregious threshold."""
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    run_id = _new_run_id()
    await store.start_run(run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)

    is_over = False
    for host in compiled.world.hosts:
        result, is_over = await store.apply_verb(run_id, "isolate", host.id)
        assert result.error is None

    # Isolating every host doesn't by itself guarantee crossing the final
    # stage's trigger — burn clock time with clean verbs until it fires,
    # same pattern as the realistic-fast-win test above.
    while not is_over:
        result, is_over = await store.apply_verb(run_id, "scan_network", None)
        assert result.error is None

    summary = await store.finalize(db, run_id)
    assert summary["outcome"] == "overreacted"
    assert summary["xp_awarded"] == 0
    assert summary["new_achievements"] == []

    await db.refresh(test_user["user"])
    assert test_user["user"].xp_total == 0


# ── Achievement counting: only credited runs, distinct scenarios ───────────
#
# Before this fix, finalize counted EVERY ActionRun the player had (any
# outcome, any scenario, repeats included). So lost or replayed runs built
# toward scenario_5 ("5 different scenarios"), and first_blood (fired only
# when that count was exactly 1) never unlocked for a player who lost a
# run before their first contain.

async def _seed_past_run(db, user_id, scenario_id, outcome):
    db.add(ActionRun(
        user_id=user_id, scenario_id=scenario_id, seed=1, mode="scenario",
        length_mode="compressed", duration_seconds=60, outcome=outcome,
    ))
    await db.flush()


async def _extra_scenario(db, n):
    scenario = Scenario(
        title=f"Extra Scenario {n}", source_type="manual",
        source_reference=f"TEST-EXTRA-{n:03d}", difficulty="practitioner",
        industry_vertical="energy", status="approved",
        decision_tree=_FAST_DECISION_TREE, compression_ratio=1.0, alert_sequence=[],
    )
    db.add(scenario)
    await db.flush()
    return scenario


async def _play_fast_contained_win(db, store, scenario, user_id):
    """The same realistic clean play as the perfect_analyst test above."""
    compiled = action_engine.compile_scenario(scenario, seed=1)
    target_host_id = next(s for s in compiled.stages if s.is_final).compromises_host_ids[0]
    run_id = _new_run_id()
    await store.start_run(run_id, user_id, scenario.id, "scenario", compiled)
    _result, is_over = await store.apply_verb(run_id, "isolate", target_host_id)
    while not is_over:
        _result, is_over = await store.apply_verb(run_id, "scan_network", None)
    summary = await store.finalize(db, run_id)
    assert summary["outcome"] == "contained"
    return summary


async def test_first_blood_unlocks_on_first_contain_after_earlier_lost_runs(db, store, fast_scenario, test_user):
    user_id = test_user["user"].id
    for outcome in ("breached", "breached", "overreacted"):
        await _seed_past_run(db, user_id, fast_scenario.id, outcome)

    summary = await _play_fast_contained_win(db, store, fast_scenario, user_id)
    assert "first_blood" in summary["new_achievements"]


async def test_scenario_5_not_earned_by_lost_runs_or_repeating_one_scenario(db, store, fast_scenario, test_user):
    """Production case from July 2026: four lost runs plus one contain, and
    five contains of the same scenario, must not count as 5 scenarios."""
    user_id = test_user["user"].id
    for _ in range(4):
        await _seed_past_run(db, user_id, fast_scenario.id, "breached")
    for _ in range(4):
        await _seed_past_run(db, user_id, fast_scenario.id, "contained")

    summary = await _play_fast_contained_win(db, store, fast_scenario, user_id)
    assert "scenario_5" not in summary["new_achievements"]
    await db.refresh(test_user["user"])
    assert "scenario_5" not in (test_user["user"].achievements or [])


async def test_scenario_5_unlocks_after_containing_five_different_scenarios(db, store, fast_scenario, test_user):
    user_id = test_user["user"].id
    for n in range(4):
        other = await _extra_scenario(db, n)
        await _seed_past_run(db, user_id, other.id, "contained_at_cost" if n % 2 else "contained")
    # A lost run on a sixth scenario must not stand in for a missing one.
    sixth = await _extra_scenario(db, 99)
    await _seed_past_run(db, user_id, sixth.id, "breached")

    summary = await _play_fast_contained_win(db, store, fast_scenario, user_id)
    assert "scenario_5" in summary["new_achievements"]
    assert "scenario_10" not in summary["new_achievements"]


async def test_lost_runs_on_new_scenarios_do_not_reach_scenario_5(db, store, fast_scenario, test_user):
    user_id = test_user["user"].id
    for n in range(3):
        other = await _extra_scenario(db, n)
        await _seed_past_run(db, user_id, other.id, "contained")
    for n in range(3, 6):
        other = await _extra_scenario(db, n)
        await _seed_past_run(db, user_id, other.id, "breached")

    summary = await _play_fast_contained_win(db, store, fast_scenario, user_id)
    assert "scenario_5" not in summary["new_achievements"]  # 4 distinct contained, not 5


# ── Technique Dossier: TechniqueEncounter persistence (finalize) ────────────
#
# fast_scenario's single gate (+2m/120s) is tagged mitre_technique=T1078 and
# is also the scenario's only (hence final) stage — burning clock time with
# scan_network until the run is over is enough to fire it, exactly like the
# achievement tests above. The teaser-mode test below uses
# fast_teaser_scenario instead (+75s gate) since teaser mode's 90s cap would
# force-end the run before fast_scenario's +2m/120s gate ever fires.

async def _play_until_over(store, run_id):
    is_over = False
    while not is_over:
        result, is_over = await store.apply_verb(run_id, "scan_network", None)
        assert result.error is None
    return is_over


async def test_finalize_persists_a_technique_encounter_row_for_an_authenticated_run(db, store, fast_scenario, test_user):
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)
    run_id = _new_run_id()
    await store.start_run(run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)
    await _play_until_over(store, run_id)

    live = await store.get(run_id)
    assert "T1078" in live.run_state.encountered_technique_ids  # sanity: the fixture's gate actually fired

    summary = await store.finalize(db, run_id)

    result = await db.execute(
        select(TechniqueEncounter).where(TechniqueEncounter.user_id == test_user["user"].id)
    )
    rows = result.scalars().all()
    assert len(rows) == 1
    assert rows[0].technique_id == "T1078"
    assert rows[0].encounter_count == 1

    # run.end summary carries this run's own techniques (name/description
    # only — the full dossier content is GET /dossier/me's job), independent
    # of the TechniqueEncounter persistence checked above.
    assert summary["techniques_encountered"] == [
        {"technique_id": "T1078", "name": "Valid Accounts", "description": (
            "Adversaries authenticate using legitimate, stolen credentials instead of "
            "exploiting a vulnerability, avoiding exploit-based detection."
        )},
    ]


async def test_finalize_does_not_persist_technique_encounters_for_an_unauthenticated_teaser_run(db, store, fast_teaser_scenario):
    """Mirrors test_finalize_skips_xp_and_achievements_for_a_teaser_mode_run_with_no_user
    — ActionRun.user_id is nullable for teaser runs, and dossier progress
    must not try to persist against a null user_id (TechniqueEncounter.user_id
    is NOT nullable).

    Uses fast_teaser_scenario (gate at +75s), not fast_scenario (gate at
    +2m/120s) — teaser mode's 90s cap (CAP_SECONDS_BY_MODE["teaser"]) would
    force-end the run before fast_scenario's gate ever fires, which would
    make the "gate fires regardless of auth" assertion below fail for a
    reason unrelated to what this test is actually checking."""
    compiled = action_engine.compile_scenario(fast_teaser_scenario, seed=1)
    run_id = _new_run_id()
    await store.start_run(run_id, None, fast_teaser_scenario.id, "teaser", compiled)
    await _play_until_over(store, run_id)

    live = await store.get(run_id)
    assert "T1078" in live.run_state.encountered_technique_ids  # the gate fires regardless of auth

    summary = await store.finalize(db, run_id)

    result = await db.execute(select(TechniqueEncounter))
    assert result.scalars().all() == []

    # The player still sees what fired during their own run even though
    # nothing persists to a (nonexistent) dossier for an unauthenticated run.
    assert summary["techniques_encountered"][0]["technique_id"] == "T1078"


async def test_finalize_increments_encounter_count_on_repeat_exposure_across_separate_runs(db, store, fast_scenario, test_user):
    compiled = action_engine.compile_scenario(fast_scenario, seed=1)

    first_run_id = _new_run_id()
    await store.start_run(first_run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)
    await _play_until_over(store, first_run_id)
    await store.finalize(db, first_run_id)

    second_run_id = _new_run_id()
    await store.start_run(second_run_id, test_user["user"].id, fast_scenario.id, "scenario", compiled)
    await _play_until_over(store, second_run_id)
    await store.finalize(db, second_run_id)

    result = await db.execute(
        select(TechniqueEncounter).where(TechniqueEncounter.user_id == test_user["user"].id)
    )
    rows = result.scalars().all()
    assert len(rows) == 1  # same (user_id, technique_id) rolled up, not a second row
    assert rows[0].encounter_count == 2
    assert rows[0].last_encountered_at >= rows[0].first_encountered_at
