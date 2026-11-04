"""Original deterministic game rules: no external model or copyrighted story assets."""

from __future__ import annotations

import hashlib
from copy import deepcopy

RULES = [
    ("时间", "每次迟到都会提前三分钟", "钟表一口气倒着咳嗽了十二下"),
    ("雨", "打伞时头顶会出现一朵室内云", "掌柜戴上泳镜，郑重收下这场天气"),
    ("影", "影子会比本人先下班", "你的影子已经替你签了字，但字迹很敷衍"),
    ("梦", "每晚梦里的片尾字幕都要念完", "掌柜把梦装进一只贴着剧透警告的茶杯"),
    ("猫", "所有猫都将称呼你为临时店长", "柜台底下传来了一声很有管理经验的喵"),
    ("闹钟", "每次打哈欠都会响起开机音乐", "掌柜先给闹钟放了三天带薪假"),
]
FALLBACKS = [
    ("说谎时耳边会响起一声收银提示", "掌柜用一把没有刻度的尺子量了量你的勇气"),
    ("走进电梯时必须向楼层自我介绍", "这东西的保质期写着：直到你开始认真为止"),
    ("每逢周三，标点符号都会晚半拍出现", "掌柜戴上白手套，把它放在了禁止合理的货架上"),
]


def initial_state() -> dict:
    return {"coins": 0, "inventory": [], "offer": None, "turn": 0, "history": [], "ending": "尚未结局"}


def safe_text(value: str) -> str:
    # Literal player objects should not create HTML, links or table rows in Dify's Markdown UI.
    return (
        value.replace("&", "＆")
        .replace("<", "＜")
        .replace(">", "＞")
        .replace("|", "｜")
        .replace("`", "｀")
        .replace("\n", " ")
        .replace("[", "［")
        .replace("]", "］")
    )


def ledger(state: dict) -> str:
    lines = [
        "## 🕰️ 离谱典当行",
        "掌柜：本店不收正常物品，只收你舍不得的离谱。",
        "",
        f"**离谱币：{state['coins']}** · 柜中物品：{len(state['inventory'])}/4 · {state['ending']}",
    ]
    if state["inventory"]:
        lines += ["", "### 柜台还记得"]
        for entry in state["inventory"]:
            lines.append(
                f"- **{safe_text(entry['item'])}**：换得 {entry['price']} 币；代价：{entry['curse']}。赎回价 {entry['price'] + 3} 币。"
            )
    if state["offer"]:
        offer = state["offer"]
        lines += [
            "",
            f"**待确认报价：{safe_text(offer['item'])} → {offer['price']} 币**",
            f"附带代价：{offer['curse']}。不喜欢就换一件重新估价；估价不会成交。",
        ]
    if state["history"]:
        lines += ["", "### 掌柜的旧账"]
        lines += [f"- {entry}" for entry in state["history"][-3:]]
    lines += [
        "",
        "**怎么玩：** 输入物品选「估价」→ 接受代价选「成交」；「赎回」需填写柜中完整物品名；「账本」查状态；「重开」清空本局。",
        "典当满 4 件会触发结局：80 币以上是「离谱行长」，否则是「奇物收藏家」。赎回会解除相应代价，但需多付 3 币。",
        "换 Dify 会话或重新打开页面时，使用相同通行证就能接着玩；换通行证开始独立角色。",
    ]
    return "\n".join(lines)


def play(current: dict, action: str, item: str) -> tuple[dict, str, bool]:
    state = deepcopy(current)
    item = item.strip()
    changed = False
    if action == "账本":
        message = "掌柜翻开旧账：你可以换会话，但不能假装没来过。"
    elif action == "重开":
        state = initial_state()
        state["turn"] = current["turn"]
        message = "掌柜把本局柜台归零。旧账仍作为历史保存，但本局从零开始。"
        changed = True
    elif action == "估价":
        if not item:
            return state, "请先填写一件离谱物品，例如：一场忘记下完的雨。\n\n" + ledger(state), False
        if len(state["inventory"]) >= 4:
            return state, "柜子已满！先赎回一件，或者重开一局。\n\n" + ledger(state), False
        if any(entry["item"] == item for entry in state["inventory"]):
            return state, "这件物品已经在柜里了，不能重复典当。\n\n" + ledger(state), False
        seed = int(hashlib.sha256(item.encode()).hexdigest()[:8], 16)
        curse, scene = FALLBACKS[seed % len(FALLBACKS)]
        for keyword, rule_curse, rule_scene in RULES:
            if keyword in item:
                curse, scene = rule_curse, rule_scene
                break
        bonus = min(len(state["inventory"]) * 2, 6)
        price = 12 + seed % 16 + bonus
        state["offer"] = {"item": item, "price": price, "curse": curse}
        callback = (
            f"他还记得你上次典当的「{safe_text(state['inventory'][-1]['item'])}」，给老客加了 {bonus} 币。"
            if state["inventory"]
            else "这是你的第一份报价，尚未扣下任何东西。"
        )
        message = f"### 掌柜验货\n{scene}。\n\n{callback}\n\n愿意用 {price} 币交换吗？先看看代价，再选「成交」。"
        changed = True
    elif action == "成交":
        offer = state["offer"]
        if offer is None:
            return state, "先选「估价」，看清报价和代价后才能成交。\n\n" + ledger(state), False
        state["inventory"].append(offer)
        state["coins"] += offer["price"]
        state["offer"] = None
        state["history"].append(f"典当「{safe_text(offer['item'])}」，获得 {offer['price']} 币。")
        message = f"成交！「{safe_text(offer['item'])}」已入柜。代价现在生效：{offer['curse']}。"
        changed = True
    elif action == "赎回":
        found = next((entry for entry in state["inventory"] if entry["item"] == item), None)
        if found is None:
            return state, "柜里没有这件物品。请按账本填写完整物品名。\n\n" + ledger(state), False
        cost = found["price"] + 3
        if state["coins"] < cost:
            return (
                state,
                f"赎回需要 {cost} 币，你只有 {state['coins']} 币。掌柜不接受画饼付款。\n\n" + ledger(state),
                False,
            )
        state["coins"] -= cost
        state["inventory"].remove(found)
        state["history"].append(f"赎回「{safe_text(item)}」，支付 {cost} 币，解除相应代价。")
        message = f"赎回成功！「{safe_text(item)}」回到你手里，对应的代价已解除。"
        changed = True
    else:
        raise ValueError("请选择估价、成交、赎回、账本或重开")
    if changed:
        state["turn"] = current["turn"] + 1
        state["history"] = state["history"][-8:]
        state["ending"] = (
            ("🏦 离谱行长" if state["coins"] >= 80 else "🗝️ 奇物收藏家") if len(state["inventory"]) == 4 else "尚未结局"
        )
    return state, message + "\n\n" + ledger(state), changed
