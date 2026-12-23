from __future__ import annotations

from hpc_operator.telemetry import cumulative_stats


def test_cumulative_stats_persists_across_reloads_and_resets_cleanly(tmp_path):
    stats_file = tmp_path / "cumulative_stats.json"

    initial = cumulative_stats.load_stats(stats_file)
    assert initial["total_games"] == 0
    assert initial["total_wins"] == 0
    assert initial["total_concede_count"] == 0
    assert initial["total_win_rate"] == 0.0

    cumulative_stats.record_game(won=True, path=stats_file)
    cumulative_stats.record_game(won=True, path=stats_file)
    cumulative_stats.record_game(won=False, path=stats_file)
    cumulative_stats.record_concede(path=stats_file)

    loaded = cumulative_stats.load_stats(stats_file)
    assert loaded["total_games"] == 3
    assert loaded["total_wins"] == 2
    assert loaded["total_concede_count"] == 1
    assert loaded["total_win_rate"] == 66.7

    reset = cumulative_stats.reset_stats(stats_file)
    assert reset["total_games"] == 0
    assert reset["total_wins"] == 0
    assert reset["total_concede_count"] == 0
    assert reset["total_win_rate"] == 0.0
    assert cumulative_stats.load_stats(stats_file)["total_games"] == 0
