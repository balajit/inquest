"""C06 velocity tests: EWMA fold goldens over synthetic sample pairs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from inquest.runtime.db import TableOutcome, TableWindowFold, fold_sample, trend_outcome


def _at(day: int) -> datetime:
    return datetime(2026, 11, day, tzinfo=UTC)


def test_first_sample_leaves_velocities_unknown() -> None:
    """Fewer than two samples means unknown velocity on every window."""
    folded = fold_sample(None, 100, _at(8))
    assert folded.fold.last_count == 100
    assert folded.fold.last_ts == _at(8)
    assert folded.fold.v_1h is None
    assert folded.fold.v_24h is None
    assert folded.fold.v_7d is None
    assert folded.fold.v_30d is None
    assert folded.cliff is False
    assert folded.shrinking is False


def test_second_sample_seeds_every_window_with_the_rate() -> None:
    """One day, plus 240 rows: every window seeds at 240 rows/day."""
    first = fold_sample(None, 100, _at(8)).fold
    second = fold_sample(first, 340, _at(9))
    assert second.fold.v_1h == 240.0
    assert second.fold.v_24h == 240.0
    assert second.fold.v_7d == 240.0
    assert second.fold.v_30d == 240.0
    assert second.cliff is False
    assert second.shrinking is False


def test_hourly_window_reacts_faster_than_monthly() -> None:
    """Large hourly alpha chases the newest rate; the monthly window lags."""
    first = fold_sample(None, 100, _at(1)).fold
    steady = fold_sample(first, 340, _at(2)).fold
    assert steady.v_1h == 240.0
    spike = fold_sample(steady, 1240, _at(3)).fold
    assert spike.v_1h == 0.5 * 900.0 + 0.5 * 240.0
    assert spike.v_30d == 0.05 * 900.0 + 0.95 * 240.0
    assert spike.v_1h > spike.v_30d


def test_zero_elapsed_time_keeps_prior_velocities() -> None:
    """A duplicate tick carries no new information, so the fold is unchanged."""
    first = fold_sample(None, 100, _at(8)).fold
    second = fold_sample(first, 340, _at(9)).fold
    repeat = fold_sample(second, 999, _at(9))
    assert repeat.fold == second
    assert repeat.cliff is False
    assert repeat.shrinking is False


def test_drop_to_zero_reports_zeroed_never_reload() -> None:
    """An emptied table resets velocities with a zeroed flag, not a cliff.

    Counts alone cannot distinguish a purge from a reload, so zero never
    accuses; the reset still denies the emptied table any hotness credit.
    """
    first = fold_sample(None, 1000, _at(8)).fold
    wiped = fold_sample(first, 0, _at(9))
    assert wiped.cliff is False
    assert wiped.shrinking is False
    assert wiped.zeroed is True
    assert wiped.fold.last_count == 0
    assert wiped.fold.v_1h == 0.0
    assert wiped.fold.v_30d == 0.0
    assert trend_outcome(wiped) is TableOutcome.ZEROED


def test_sharp_nonzero_drop_stays_reload_suspected() -> None:
    """Reload-suspected is reserved for qualifying drops that remain nonzero."""
    first = fold_sample(None, 1000, _at(8)).fold
    dropped = fold_sample(first, 100, _at(9))
    assert dropped.cliff is True
    assert dropped.zeroed is False
    assert trend_outcome(dropped) is TableOutcome.RELOAD_SUSPECTED


def test_trend_mapping_prefers_fold_over_single_read() -> None:
    """Shrinkage and zeroing map to trends; a calm fold maps to nothing.

    The mapper never sees the read's guard signal: capture-owned outcomes
    and poller-owned trends are separate maps with separate writers.
    """
    first = fold_sample(None, 1000, _at(1)).fold
    shrinking = fold_sample(first, 900, _at(2))
    assert trend_outcome(shrinking) is TableOutcome.CHURN
    calm = fold_sample(fold_sample(None, 100, _at(1)).fold, 110, _at(2))
    assert trend_outcome(calm) is None
    emptied = fold_sample(fold_sample(None, 100, _at(1)).fold, 0, _at(2))
    assert trend_outcome(emptied) is TableOutcome.ZEROED


def test_negative_cliff_zeroes_windows_and_flags_reload() -> None:
    """Losing more than half the rows is a reload: velocities zero, cliff set."""
    first = fold_sample(None, 1000, _at(8)).fold
    second = fold_sample(first, 700, _at(9))
    assert second.cliff is False
    assert second.shrinking is True
    assert second.fold.v_1h == -300.0
    wiped = fold_sample(second.fold, 100, _at(10))
    assert wiped.cliff is True
    assert wiped.shrinking is False
    assert wiped.fold.v_1h == 0.0
    assert wiped.fold.v_30d == 0.0


def test_steady_shrinkage_flags_churn_without_cliff() -> None:
    """Mild shrinkage on every known window reads as churn, not reload."""
    first = fold_sample(None, 1000, _at(1)).fold
    second = fold_sample(first, 900, _at(2))
    assert second.cliff is False
    assert second.shrinking is True
    third = fold_sample(second.fold, 820, _at(3))
    assert third.cliff is False
    assert third.shrinking is True


def test_mixed_windows_are_not_shrinkage() -> None:
    """Churn needs every known window negative; a rebounding hour vetoes it."""
    first = fold_sample(None, 100, _at(1)).fold
    down = fold_sample(first, 90, _at(2)).fold
    assert down.v_1h == -10.0
    up = fold_sample(down, 200, _at(3))
    assert up.fold.v_1h == 0.5 * 110.0 + 0.5 * -10.0
    assert up.shrinking is False
    assert up.cliff is False


def test_poller_outcomes_cover_the_trend_vocabulary() -> None:
    """The poller maps cliffs and shrinkage onto the closed outcome pair."""
    assert TableOutcome.RELOAD_SUSPECTED.value == "reload-suspected"
    assert TableOutcome.CHURN.value == "churn"
    assert TableOutcome.ZEROED.value == "zeroed"
    assert TableWindowFold(last_count=7, last_ts=_at(8)).v_1h is None


def test_rate_scales_with_elapsed_days() -> None:
    """A 12-hour gap doubles the daily rate relative to a full day."""
    first = fold_sample(None, 0, _at(8)).fold
    half_day = first.last_ts + timedelta(hours=12)
    folded = fold_sample(first, 120, half_day)
    assert folded.fold.v_24h == 240.0
