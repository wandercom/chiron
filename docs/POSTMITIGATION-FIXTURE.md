# Report-only post-mitigation fixture

`scripts/postmitigation_fixture.py` classifies an already assembled **synthetic**
refactoring evidence packet. It is not a scanner, refactoring engine, installed
Factory command, review client, or authorization mechanism. It does not execute
target code, produce a patch, query a repository, contact a service, or change
any source or board. Only the report is printed to stdout.

    python scripts/postmitigation_fixture.py --fixture /path/to/fixture.json --now 1500

The fixture is a bounded strict `postmitigation-packet/1` JSON object with a
pinned context, finding, normalized detector report, optional native
`factory-refactor-candidate/1` plan and verified-patch receipt, optional
normalized review receipt, and separate synthetic witness pins. Receipt
strings retain their raw JSON byte digest; native object pins use the existing
sorted compact SHA-256 convention. A matching digest is not authority, and
synthetic witness booleans are not an authenticated human identity.

Stages are finding-observed, report-only, proposed, tested,
review-outstanding, accepted-source, held, or unknown. Accepted-source is a
**fixture classification only**; it requires all exact recipe, independent
behavior, measured patch tree and matching synthetic named current-head review
and merge evidence. It never means production acceptance. Every result has
`fixture_only: true`, `authority: none`, `effects: 0`, worker activity
unconfirmed, and production acceptance not evaluated. Source expiry is
exclusive; a stale or mismatched receipt cannot advance the stage.

The only eligible refactoring rule here is the existing
`simplify-boolean-return` candidate. See [REFACTOR-CANDIDATE.md](REFACTOR-CANDIDATE.md)
for the distinct actual plan and independently authorized scratch verification.
Functional-core/layer coverage and calibrated feedback are existing advisory
reports, not patch or review authority. A native production adapter that can
establish evidence custody, current repository identity and review eligibility
is outside this fixture. No real receipt is implied by fixture-shaped inputs.

The independent synthetic oracle is run explicitly in the Factory CI gate:

    POSTMITIGATION_SCRIPT="$PWD/scripts/postmitigation_fixture.py" \
      python tests/fixtures/postmitigation/independent.py

No provider, credential, artifact disclosure, activation, actual review or
patch operation is part of that test.
