"""Keep optional review rendering outside the runners' locks and result contracts."""
import os
import sys


def update_guide(workspace, feature, *, rollback=False):
    if os.environ.get("AUTOBIZ_REVIEW_GUIDE", "1") == "0":
        return
    try:
        from hooks.json_writer_common import resolve_feature, resolve_workspace
        from hooks.review_guide import refresh

        # Automatic refreshes report failures only. Presentation hints never request another turn.
        refresh(resolve_workspace(workspace), resolve_feature(feature), invalidate=rollback)
    except Exception as exc:
        print(f"检视页未更新 ({type(exc).__name__})，可用 review_guide.py rebuild 查看原因。", file=sys.stderr)
