"""Suite-wide isolation: nothing a test does may land in this machine's own state."""
import os
import tempfile

# lib/worktree_remove.py records where removals happened; tests remove worktrees in temp
# repos, and those paths must not be written into ~/.claude.
os.environ.setdefault("WORKTREE_TRASH_STATE", os.path.join(tempfile.mkdtemp(prefix="wt-trash-state-"), "parents"))
