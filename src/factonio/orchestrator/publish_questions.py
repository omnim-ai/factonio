"""What the owner is asked before a change is published, and when two proposals are the same."""

from __future__ import annotations

from typing import Any


def publish_terms(d: dict[str, Any]) -> dict[str, Any]:
    mode = "draft" if d["draft"] else "ready for review"
    return {"question": f"Publish {d['repo']} from {d['branch']} into {d['base']}?",
            "why": f"Every Unit passed review or you accepted its review at commit {d['head'][:8]}.\n"
                   f"Remote: {d['remote']} ({d['host']}). Open as {mode}.\nTitle: {d['title']}\nDescription:\n{d['body']}\n",
            "blocks": "Publication", "recommended": "publish", "options": [
                {"id": "publish", "label": "Publish", "consequence": "Push this commit and open the change. Do not merge it."},
                {"id": "not_now", "label": "Not now", "consequence": "Keep the change local. Do not ask again on these terms."}]}


def same_publish(a: dict[str, Any], b: dict[str, Any]) -> bool:
    from ..ledger.questions import same_delivery
    return (same_delivery(a, b)
            and all(a.get(k) and a[k] == b.get(k) for k in ("branch", "base", "head", "remote")))
