from copy import deepcopy

from pawnshop.game import initial_state, play


def test_quotes_require_confirmation_and_previous_deals_change_next_offer():
    empty = initial_state()
    quoted, _, changed = play(empty, "估价", "一场忘记下完的雨")
    assert changed and quoted["coins"] == 0 and not quoted["inventory"]
    traded, _, _ = play(quoted, "成交", "")
    assert traded["coins"] == quoted["offer"]["price"]
    fresh_quote, _, _ = play(empty, "估价", "一只想辞职的影子")
    returning_quote, reply, _ = play(traded, "估价", "一只想辞职的影子")
    assert returning_quote["offer"]["price"] == fresh_quote["offer"]["price"] + 2
    assert "一场忘记下完的雨" in reply
    assert empty == initial_state()


def test_redemption_requires_money_and_removes_the_corresponding_curse():
    state, _, _ = play(initial_state(), "估价", "一场忘记下完的雨")
    state, _, _ = play(state, "成交", "")
    original = deepcopy(state)
    blocked, reply, changed = play(state, "赎回", "一场忘记下完的雨")
    assert not changed and blocked == original and "需要" in reply
    state, _, _ = play(state, "估价", "一只想辞职的影子")
    state, _, _ = play(state, "成交", "")
    redeemed, reply, changed = play(state, "赎回", "一场忘记下完的雨")
    assert changed and "代价已解除" in reply
    assert [item["item"] for item in redeemed["inventory"]] == ["一只想辞职的影子"]


def test_capacity_ending_and_reset():
    state = initial_state()
    for item in ("一场忘记下完的雨", "一只想辞职的影子", "失眠的闹钟", "过期的梦"):
        state, _, _ = play(state, "估价", item)
        state, _, _ = play(state, "成交", "")
    assert len(state["inventory"]) == 4 and state["ending"] != "尚未结局"
    blocked, _, changed = play(state, "估价", "第五件物品")
    assert not changed and blocked == state
    reset, _, _ = play(state, "重开", "")
    assert reset["coins"] == 0 and not reset["inventory"] and reset["offer"] is None
    assert reset["turn"] > state["turn"]
