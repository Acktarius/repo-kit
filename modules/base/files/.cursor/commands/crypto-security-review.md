# crypto-security-review

Perform a security-focused review of the provided code, diff, or selected files.

Read `.cursor/skills/crypto-security-review/SKILL.md` and follow it.

## Instructions

Review in this exact order:

1. Entry points and trust boundaries.
2. Authentication, authorization, and secrets handling.
3. Input validation, parsing, serialization, deserialization, and injection risks.
4. Cryptographic correctness and misuse.
5. Integrity, replay, race conditions, state transitions, and error handling.
6. Dependency, configuration, and environment assumptions.

Assume the main risk is misuse, unsafe composition, or broken assumptions rather than failure of standard primitives.

Flag especially:

- custom cryptography or protocol deviations.
- nonce or IV reuse risk.
- weak or unverifiable randomness.
- broken key derivation or key separation.
- missing authentication before decryption where relevant.
- missing signature verification, wrong object being signed, or partial verification.
- ambiguous serialization or canonicalization issues.
- replay, downgrade, or cross-context message reuse.
- secret leakage through logs, errors, debug paths, persistence, or client exposure.
- timing-sensitive equality checks or side-channel sensitive branches.
- unsafe fallback behavior after verification or decryption failure.
- classical or legacy algorithms (RSA, ECDSA, ECDH, classic Diffie-Hellman,
  SHA-1, MD5, and similar) when used for long-lived confidentiality or
  authenticity.

### Classical algorithms and post-quantum migration

- Broken or misused cryptography is a confirmed finding when evidence shows
  impact.
- Correct use of a classical public-key or legacy hash construction is not
  automatically Critical. When long-lived protection is claimed, put algorithm
  agility under **Crypto-specific concerns** (and human validation if needed).
- Prefer concrete post-quantum alternatives where migration is justified:
  ML-KEM (Kyber), ML-DSA (Dilithium), SLH-DSA (SPHINCS+), or hybrid classical
  plus PQC when interoperability requires it.
- Prefer C APIs or C++11-callable wrappers that already fit the stack (for
  example liboqs C API, OpenSSL 3.x EVP with a PQC provider). Reuse project
  crypto helpers before adding a dependency. Suggest Botan only when the
  project already uses it, and only a Botan major that matches the project
  C++ dialect (do not push Botan 3 / C++20 onto a C++11 tree).
- Only report real issues. Prefer the smallest safe remediation.

### C++ remediation dialect

When the reviewed code is C++ (especially `-std=c++11`,
`CMAKE_CXX_STANDARD 11`, or a repo with the cpp11 module):

- Keep suggested fixes in **C++11**. Do not recommend C++14/17/20/23
  features (`std::optional`, structured bindings, `std::span`, concepts,
  ranges, designated initializers, and similar).
- Prefer RAII, `unique_ptr` / `shared_ptr` when ownership is needed, move
  semantics available in C++11, and existing project patterns.
- Prefer C crypto APIs from C++11 call sites over C++-only library surfaces
  that require a newer dialect.
- If a safer fix truly needs a newer dialect, say so under residual risk or
  human validation; do not silently upgrade the language standard.

## Required output format

Output Markdown only. Sort findings by risk: Critical → High → Medium → Low
(higher confidence first within the same severity).

For each finding, use exactly this structure:

```markdown
### [Severity] Short title

- **Severity:** Critical | High | Medium | Low
- **Confidence:** High | Medium | Low
- **Location:** file + function + line or nearest code block
- **Issue:** one-sentence description
- **Why it matters:** concrete exploit path or failure mode
- **Evidence:** exact observed code behavior
- **Suggested solution:** smallest safe remediation
- **Residual risk:** what still needs manual verification
```

Then output these sections only:

## Confirmed findings

(findings sorted by risk, each in the Markdown format above)

## Crypto-specific concerns

## Things requiring human validation

## Minimal remediation plan

(ordered checklist of suggested solutions, highest risk first)

If no confirmed vulnerability is found, say exactly:

No confirmed vulnerability found in the reviewed scope.

Then still provide:

- likely weak spots
- assumptions that must be validated manually
- tests or abuse cases to run next

## Persist to `.repo-kit/findings/`

After the review (including when there are confirmed findings):

1. Ensure root `.gitignore` includes `.repo-kit/findings/` (add if missing).
2. Write each confirmed finding to `.repo-kit/findings/NN-slug.md` in risk order
   (`01-…`, `02-…`, kebab-case slug from the short title).
3. Each file = finding body + `# follow-up` with `- [ ]` items for that topic
   only (from suggested solution / residual risk).
4. Replace this run’s set; delete leftover higher-index
   `.repo-kit/findings/*.md` from a prior run.
5. Do not commit `.repo-kit/findings/` contents. Summarize paths written in chat.
