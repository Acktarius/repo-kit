# Analyse fonctionnelle

## Need

The product serves <user> by <action> on <object>.

## Bete a cornes

| Question | Answer |
| --- | --- |
| Who does it serve? | |
| What does it act on? | |
| What is its purpose? | |

## Function listing

FP = main function, FC = constraint or service function. IDs stay stable (`FP1`, `FC1`, …). Never renumber; mark deprecated instead.

Weights are 1-5 (5 = critical). `AI weight` is assessed by the agent; humans may fill `Human weight`, which wins. `Effective weight` = Human weight if set, else AI weight. The checker reports a stale Effective weight; `--write` refreshes that derived column and never overwrites AI or Human weight.

`Depends on` lists function IDs and `EXT:` external elements, comma-separated. `A --> B` means A depends on B. External elements are not weighted functions.

| ID | Type | Definition | AI weight | Human weight | Effective weight | Depends on | Rationale |
| --- | --- | --- | --- | --- | --- | --- | --- |
| FP1 | FP | | | | | | |
| FC1 | FC | | | | | FP1, EXT:user | |

## Pieuvre

Generated from `Depends on`. `A --> B` means A depends on B. Regenerate with `python3 .cursor/skills/af-av/scripts/af_av_check.py --write`.

<!-- af-av:mermaid:start -->
```mermaid
flowchart LR
  FP1["FP1: main function"]
  FC1["FC1: constraint"]
  EXT_user(("user"))
  FC1 --> FP1
  FC1 --> EXT_user
```
<!-- af-av:mermaid:end -->

## Solution sketches

| ID | Sketch or existing choice | DEC link |
| --- | --- | --- |
