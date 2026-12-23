"""Render the compact match report without reading move records or engine files."""

_REASONS = {
    "no_pieces": "一方无子",
    "no_legal_moves": "无合法走法",
    "threefold_repetition": "三次重复",
    "no_capture_80": "连续 80 手未吃子",
    "ply_limit": "达到手数上限",
}


def _mean(value):
    return "—" if value is None else f"{value:,.2f}"


def _switch(enabled):
    return "开启" if enabled else "关闭"


def render_summary(report: dict) -> str:
    """Return a Chinese Markdown summary, including partial or unscored runs."""
    plan, paired = report["schedule"], report["paired"]
    players = (("当前方", report["current"]), ("对照方", report["opponent"]))
    results = report["current_results"]
    rate = paired["score_rate"]
    score = "暂无数据" if rate is None else f" {rate:.2%}"
    opening = "内置开局"
    if plan["mode"] == "generated":
        opening = f"随机开局，种子 {plan['seed']}，每组预走 {plan['opening_plies']} 手"
    reasons = "、".join(f"{_REASONS.get(key, key)} {n} 局" for key, n in sorted(paired["reasons"].items()))
    lines = [
        "# 苏拉卡尔塔棋 AI 换色评测",
        "",
        f"**当前方配对得分率{score}**。"
        f"共记录 {sum(results.values())} 局，{paired['scored_pairs']} 组计分，"
        f"{paired['unresolved_pairs']} 组含未决对局，{paired['unpaired_games']} 局尚未配对。",
        "",
        f"计划使用 {plan['pairs']} 组{opening}。每组交换执色各下一局。"
        f"双方基础深度 {report['depth']} 层，每手预算 {report['time_ms']} 毫秒，"
        f"残局自动加深{_switch(report['endgame_bonus'])}，预走后每局最多 {report['max_plies']} 手。",
        "",
        "| 角色 | 估值方案 | 搜索引擎 | LMR | Python 源码 | C++ 源码 |",
        "|---|---|---|---|---|---|",
    ]
    for label, player in players:
        backend = "C++" if player["backend"] == "native" else "Python"
        native = player.get("native_source_sha256", "—")[:12]
        lines.append(f"| {label} | `{player['profile']}` | {backend} | {_switch(player['lmr'])} "
                     f"| `{player['engine_sha256'][:12]}` | {native} |")

    lines.extend([
        "",
        f"源码和开局均用 SHA-256 前 12 位标识。本次开局为 `{plan['openings_sha256'][:12]}`。",
        "",
        "## 当前方战绩",
        "",
        "| 执色 | 胜 | 和 | 负 | 未决 |",
        "|---|---:|---:|---:|---:|",
    ])
    colors = paired["by_color"]
    for label, row in (("黑", colors["black"]), ("红", colors["red"]), ("合计", results)):
        lines.append(f"| {label} | {row['win']} | {row['draw']} | {row['loss']} | {row['unresolved']} |")
    scores = paired["pair_scores"]
    test = paired["sign_test"]
    p = test["p_two_sided"]
    sign = "没有分出胜负的组，无法检验" if p is None else f"双侧精确符号检验 p = {p:.5g}"
    lines.extend([
        "",
        f"对局结束原因包括{reasons}。" if reasons else "暂无已记录的对局。",
        "",
        "每局胜得 1 分，和得 0.5 分，负得 0 分。两局均有结果的组才计分，每组满分 2 分。"
        "得分率为实际总分除以计分组的满分之和。达到手数上限记为未决。",
        "",
        "| 每组得分 | 0 | 0.5 | 1 | 1.5 | 2 |",
        "|---|---:|---:|---:|---:|---:|",
        "| 组数 | " + " | ".join(str(scores[key]) for key in ("0", "0.5", "1", "1.5", "2")) + " |",
        "",
        f"按组计，当前方赢 {test['wins']} 组，平 {test['ties']} 组，输 {test['losses']} 组。{sign}。"
        "检验排除平分组，假设各组相互独立，只衡量胜负方向的偏差。"
        "样本较少、未决较多或开局相似时，应谨慎解读。",
        "",
        "## 搜索表现",
        "",
        "| 角色 | 搜索手数 | 平均完成层数 | 平均耗时（毫秒） | 主搜索节点 | 每手平均主搜索节点 | 用尽单步预算次数 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    for label, player in players:
        moves, nodes = player["moves"], player["nodes"]
        lines.append(f"| {label} | {moves:,} | {_mean(player['mean_depth'])} | {_mean(player['mean_ms'])} "
                     f"| {nodes:,} | {_mean(nodes / moves if moves else None)} | {player['timeouts']:,} |")
    lines.extend(["", "搜索统计包含未决对局，排除预走手。主搜索节点不含静态搜索节点。"
                  "实际单步预算可能随局面调整。达到单步预算时停止加深，对局继续。"])
    return "\n".join(lines) + "\n"
