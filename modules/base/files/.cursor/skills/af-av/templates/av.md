# Analyse de la valeur

Weights come from the `Effective weight` column of [af.md](af.md). Prefer one AF function per criterion. If a criterion lists several function IDs, its weight is the maximum of those Effective weights. A function ID must not appear in more than one criterion.

## Criteria

| ID | Criterion | From function | Weight |
| --- | --- | --- | --- |
| C1 | | | |

## Alternatives

| ID | Alternative | Notes |
| --- | --- | --- |
| A1 | Current choice | |
| A2 | Do nothing | |

## Scoring

Raw scores are integers 1-5. Mark a proposed score as `3 (proposed)`. Leave a cell blank or write `unknown` when evidence is missing. A blank is unscored; it is not zero.

Criterion `Weight` must match the AF mapping above. The **Total** row is the weighted total, not a raw score:

`weighted total = sum over criteria of (raw score × criterion weight)`

Compute a numeric total only when every criterion for that alternative has a known raw score. Otherwise leave the total blank or `incomplete`.

| Criterion | Weight | A1 | A2 |
| --- | --- | --- | --- |
| C1 | | | |
| **Total** | | | |

## Cost and value

`Weighted score` is the weighted total from the scoring table. Compute `Value / cost` only when that total is complete.

| Alternative | Cost estimate | Weighted score | Value / cost |
| --- | --- | --- | --- |

## Improvement actions

| Action | Function IDs | Slice |
| --- | --- | --- |

## Roadmap link

Map actions to slices in [roadmap](roadmap.md).

## Risks

| Risk | Functions affected | Mitigation |
| --- | --- | --- |
