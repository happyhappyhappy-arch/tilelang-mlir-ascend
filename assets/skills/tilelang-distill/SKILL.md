---
name: tilelang-distill
description: Optional post-optimization distillation of verified kernel optimization patterns and falsified anti-patterns into the shared or target-specific knowledge base.
---

# TileLang Distill

Distill durable, reusable engineering knowledge after a verified optimization session so future runs avoid dead ends and start closer to roofline. Skip distillation if an experiment produced only one-off shape tuning without a general mechanism.

## Where Knowledge Lives

- **Target-agnostic** (`knowledge/`): Universal evaluation invariants, algorithmic family playbooks (`knowledge/families/<family>/PLAYBOOK.md`), and cross-backend tiling/roofline principles.
- **Target-specific** (`targets/<target>/knowledge/`): Hardware-specific micro-architecture patterns (`patterns/*.md`) and falsified directions (`patterns/falsified/*.md`).

Start from the templates in `knowledge/templates/`:
- `pattern-card.md` — a verified optimization technique with measurable gain.
- `falsified-card.md` — a plausible idea disproven by modeling, profiling, or hardware runs.
- `family-playbook.md` — operator-family architecture guide.

## Quality Bar

Every distilled card must:
1. **Explain the physical mechanism**: State what bottleneck signal triggered it, why it works (or failed) quantitatively (e.g., memory traffic, stall cycles, MFU/BWU delta), and the exact boundary where it stops applying.
2. **Stay clean and portable**: Strip private machine paths, local hostnames, temporary run IDs, and unverified speculation.
3. **Preserve scope honesty**: Never put vendor-specific intrinsics or hardware assumptions into `knowledge/`; keep them under `targets/<target>/knowledge/`.

## Verification

1. Add or update the card entry in the relevant `INDEX.md` (if present).
2. Confirm the card is discoverable and readable via Layer 0:
   ```bash
   tl-harness kb --target <target> --query "<keyword>"
   tl-harness kb --target <target> --read "<relative/card.md>"
   ```
3. Run repository tests (`python3 -m pytest -q`) before committing.
