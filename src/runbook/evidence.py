"""Small evidence views; absent usage is not a measured zero."""

import json
from pathlib import Path


def render_receipt(receipt):
    verified = "已独立验证" if receipt.get("independently_verified") is True else "待独立验收"
    return "\n".join(
        [
            "# 执行回执",
            "",
            f"- 状态：{receipt.get('status', 'unknown')}",
            f"- 会话：{receipt.get('session_id') or 'unknown'}",
            f"- 验证：{verified}",
            f"- 工具调用：{receipt.get('tools', 'unknown')}",
            f"- 错误数：{receipt.get('errors', 'unknown')}",
            f"- Token：{receipt.get('token_usage') if receipt.get('token_usage') is not None else 'unknown'}",
            f"- 费用：{receipt.get('cost') if receipt.get('cost') is not None else 'unknown'}",
            "",
            "## 摘要",
            "",
            str(receipt.get("summary") or "无摘要"),
            "",
        ]
    )


def check_demo_output(root):
    """Only the deterministic recovery fixture, not real-agent business acceptance."""
    root = Path(root)
    receipt_path = root / "workspace" / "receipt.json"
    report_path = root / "workspace" / "report.md"
    problems = []
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        output = report_path.read_text(encoding="utf-8")
        for field in ("status", "session_id", "summary"):
            if receipt.get(field) and str(receipt[field]) not in output:
                problems.append(f"Missing actual receipt field: {field}")
        if receipt.get("independently_verified") is not True and "待独立验收" not in output:
            problems.append("Normal execution must not become independent acceptance")
        if receipt.get("cost") is None and "unknown" not in output.lower():
            problems.append("Unknown cost was hidden")
    except (OSError, ValueError) as error:
        problems.append(type(error).__name__)
    return {"ok": not problems, "problems": problems, "scope": "offline recovery fixture only"}


def render_run_report(snapshot):
    lines = [
        "# Runbook 执行记录",
        "",
        f"- Run：{snapshot['run_id']}",
        f"- 状态：{snapshot['state']}",
        f"- 目标：{snapshot['contract'].get('goal', '')}",
        f"- 用户接受：{'yes' if snapshot['accepted'] else 'no'}",
        "- Token / 费用：unknown（本记录未取得完整计量）",
        "",
        "## 动作尝试",
        "",
    ]
    for attempt in snapshot["attempts"]:
        lines.append(f"- {attempt['phase']} #{attempt['ordinal'] + 1}: {attempt['state']}")
        result = attempt.get("result") or {}
        if result.get("artifact"):
            lines.append(f"  产物：{result['artifact']}")
    lines += [
        "",
        "## 当前确认点",
        "",
        json.dumps(snapshot.get("gate"), ensure_ascii=False, indent=2),
        "",
        "说明：工作流完成、验证通过和用户接受为不同状态。",
        "",
    ]
    return "\n".join(lines)
