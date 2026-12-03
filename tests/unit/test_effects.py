import itertools

from reviewer_bot import effects


def test_pipeline_follows_the_agents_and_only_moves_forward():
    s = effects.stage_for("tool", "Bash git log", "checkout", 0, 0)
    assert s == "checkout"
    s = effects.stage_for("skill", "code-review", s, agents_running=3, agents_total=3)
    assert s == "agents"
    s = effects.stage_for("done", "2 findings", s, agents_running=0, agents_total=3)
    assert s == "merge"
    assert effects.stage_for("skill", "late", s, agents_running=1, agents_total=4) == "merge"  # never back
    assert effects.stage_for("tool", "writing the verdict", s, 0, 3) == "verdict"


def test_sparkline_scales_and_keeps_zero_flat():
    line = effects.sparkline([0, 1, 4, 8])
    assert len(line) == 4 and line[0] == "▁" and line[-1] == "█"
    assert effects.sparkline([]) == ""


def test_count_up_eases_to_the_target():
    vals = [effects.count_up(100, f) for f in range(14)]
    assert vals[0] == 0 and vals[-1] == 100
    assert all(a <= b for a, b in itertools.pairwise(vals))


def test_shake_decays_to_zero():
    assert effects.shake(0) != 0 and effects.shake(20) == 0


def test_confetti_falls_within_the_box():
    c = effects.Confetti(20, 5, n=30, seed=1)
    seen = 0
    for _ in range(30):
        grid = c.step()
        assert len(grid) == 5 and all(len(r) == 20 for r in grid)
        seen += sum(cell is not None for row in grid for cell in row)
    assert seen > 0


def test_bar_has_a_moving_glow():
    a = [lit for _, lit in effects.bar(3)]
    b = [lit for _, lit in effects.bar(6)]
    assert any(a) and a != b


def test_budget_meter_fills_and_glows_only_inside_the_fill():
    from reviewer_bot import effects

    cells = effects.meter(0.5, frame=0, width=8)
    assert [c for c, _ in cells] == ["▰"] * 4 + ["▱"] * 4
    for f in range(40):
        kinds = [k for _, k in effects.meter(0.5, f, 8)]
        assert "glow" not in kinds[4:] and kinds.count("glow") <= 1
    assert [k for _, k in effects.meter(0, 3, 4)] == ["empty"] * 4
    assert [c for c, _ in effects.meter(2.0, 0, 4)] == ["▰"] * 4  # over budget stays full


def test_reveal_and_cost_swap():
    from rich.text import Text

    from reviewer_bot import effects
    from reviewer_bot.tui import _swap_cost

    assert [effects.reveal(10, f) for f in (0, 2, 100)] == [1, 4, 10]
    line = Text("  Estimated cost  ~$1.00   rough default")
    assert _swap_cost(line, "~$0.42").plain == "  Estimated cost  ~$0.42   rough default"
