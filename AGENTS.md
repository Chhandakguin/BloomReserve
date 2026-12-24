# Agent Instructions — BloomReserve

## Private Documentation Policy
1. **Consult the Latest Version (`private_docs/`):** Locked plans, technical specifications, validation logs, project state, and goal statements live locally in `private_docs/` (gitignored via `/private_docs/`).
   - Always locate and read the **highest semantic version** (`_X_Y_Z.MD`) of each document:
     - `private_docs/MASTER_PLAN_<X_Y_Z>.MD` (current: `private_docs/MASTER_PLAN_1_0_0.MD`)
     - `private_docs/TECHNICAL_SPEC_<X_Y_Z>.MD` (current: `private_docs/TECHNICAL_SPEC_1_0_0.MD`)
     - `private_docs/VALIDATION_<X_Y_Z>.MD` (current: `private_docs/VALIDATION_1_0_0.MD`)
     - `private_docs/PROJECT_STATE_<X_Y_Z>.MD` (current: `private_docs/PROJECT_STATE_1_0_0.MD`)
     - `private_docs/goal.txt`
2. **Preserve Older Versions Locally:** When revising any private Markdown document, **never overwrite or delete older `_X_Y_Z.MD` revisions**. Keep all prior versions in `private_docs/` and write the new revision with an incremented `_X_Y_Z.MD` suffix (e.g., `_1_0_1.MD` or `_1_1_0.MD`).
3. **Never Track Private Docs or Secrets:** Never commit or force-add `private_docs/` or `.env` to Git.
