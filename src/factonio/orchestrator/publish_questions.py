"""What the owner is asked before a change is published, and when two proposals are the same."""

from __future__ import annotations

from typing import Any


def publish_terms(d: dict[str, Any]) -> dict[str, Any]:
    mode = "draft" if d["draft"] else "ready for review"
    return {"question": f"Publish {d['repo']} from {d['branch']} into {d['base']}?",
            "why": f"Local review passed at {d['head']}. Remote: {d['remote']} ({d['host']}). Open as {mode}.\n"
                   f"Title: {d['title']}\nDescription:\n{d['body']}\n\n{d['marker']}",
            "blocks": "Publication", "recommended": "publish", "options": [
                {"id": "publish", "label": "Publish", "consequence": "Push this commit and open the change. Do not merge it."},
                {"id": "not_now", "label": "Not now", "consequence": "Keep the change local. Do not ask again on these terms."}]}


def same_publish(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return all(a[k] == b[k] for k in ("slug", "repo", "branch", "head", "base", "remote", "target", "title", "body", "draft"))
