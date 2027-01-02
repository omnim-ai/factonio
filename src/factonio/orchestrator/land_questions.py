"""The landing the owner can recognize, and the exact terms that must not change."""

from typing import Any


def land_terms(d: dict[str, Any]) -> dict[str, Any]:
    cid = d["change_id"]
    name = f"#{cid}" if isinstance(cid, int) else f"branch {cid}"
    proof = d["initial"]["authorization"]
    checks = ", ".join(proof["checks"]) or "No additional forge checks reported"
    reviews = "Owner accepted the review" if d["initial"].get("countersigned") else "Verification passed"
    if proof["verify_state"] == "untracked":
        reviews = "No Verify round was recorded"
    flags = ["release the source branch locally" if d["delete_branch"] else "keep the source branch"]
    if d["allow_stacked_merge"]:
        flags.append("allow merging into the parent branch")
    if d["allow_patch_continuity"]:
        flags.append("allow a proven identical patch")
    source = d['source'] or (d['repo'] if d['initial'].get('is_cross_repository') is False or isinstance(cid, str)
                             else 'an unidentified repository')
    return {"question": f"Land {name} onto branch {d['base']} at commit {d['head'][:8]}?",
            "why": f"Target {d['repo']} on {d['host']}, from {source} branch {d['branch']}.\n"
                   f"Merge Gate passed. {reviews}. {checks}.\nMethod: {d['method']}; {', '.join(flags)}.",
            "blocks": "Landing", "recommended": "land", "options": [
                {"id": "land", "label": "Land", "consequence": "Recheck the gates and land this commit on the target branch."},
                {"id": "not_now", "label": "Not now", "consequence": "Leave it open. Do not ask again for this commit."}]}


def same_land(a: dict[str, Any], b: dict[str, Any]) -> bool:
    # The mark binds the original proposal; missing or changed executable operands still stop it.
    from ..ledger.questions import same_delivery
    return (same_delivery(a, b)
            and all(a.get(k) and a[k] == b.get(k) for k in ("branch", "base", "head"))
            and "source" in a and "source" in b and a["source"] == b["source"])
