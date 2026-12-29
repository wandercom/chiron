# How We Write Contracts

A contract says what must be true when the work is done, where each boundary is, and what crosses it. It is written before the code and the tests, from the user's request. The Coder builds to it and the Tester tests to it. Neither sees the other's work, so the contract is the only thing that makes the two meet.

The Validator writes it. The Orchestrator challenges it. The Coder and the Tester question it. Only the Validator changes it, and only from the user's intent or new evidence, never to fit a candidate.

Rules are cited by ID (K#). Companions: [How We Architect Systems](ARCHITECTURE.md) for where boundaries go (A#), [How We Test](TESTING.md) for evidence (T#), [How We Review](REVIEW.md) for the design passes and challenge lenses, [Whose Word Counts](AUTHORITY.md) for where a requirement comes from.

---

## Size

A contract is as large as the work, and it is never paperwork.

| The work | The contract |
|---|---|
| One place, recoverable, no new interface | A few lines in the brief: the outcome, when it is done, what must not change |
| A new or changed interface, or more than one component | A contract file, checked and rendered by `harness/work_contract.py` |
| Any Critical surface | A contract file, however small the change |

The file is a tool for the Validator. Nobody signs it, and no launch waits for one.

---

## Before writing: understand, then challenge

**K1. Know the problem before the answer.** Find out what the system does and for whom, what failure costs and who pays, what was tried before, what it depends on, and what depends on it. Look in the code, the records and the history first. A question the repository can answer is not a question for the user.

**K2. Restate the request in plain technical terms.** Keep every requirement and add none. The restatement is the outcome. When it differs from what the user asked, the user's words win.

**K3. Attack your own draft.** Read it once as each of these, and fix what you find:
- *The worst reader:* what is the worst result that still satisfies these words?
- *The contrarian:* is this the real problem, or a solution somebody already picked?
- *The two seniors:* where would two good engineers disagree on whether the result is correct?
- *The skeptic:* how could every check pass and the user still not have what they asked for?

**K4. Always ask about ownership, stored data and shared names.** These hide the expensive defects:
- If two components disagree about a value, which one is right? (A1)
- What happens when something this depends on is stale, slow or gone?
- What is stored, what in it is personal or secret, what must be erasable, and what must be kept?
- What exact name, role, field or address does each side of the boundary use, and where is that written down? See [boundary identifiers](../practices/boundary-identifiers.md).

---

## What a contract states

**K5. The outcome, and when it is done.** Each done statement is something a person can observe. "A guest can pay with a saved card" is one. "Payments work well" is not.

**K6. What is out of scope.** Name the nearest things a reader would expect and will not get.

**K7. Constraints, each with its violation.** A constraint names the rule, what a violation looks like from outside, why it matters, and which components it binds. A rule whose violation nobody can describe cannot be tested, so it is not a constraint yet. Severity is `must`, `should` or `may`.

**K8. Components at public boundaries only.** Each has a purpose, a criticality ([Evidence and consequences](../SOFTWARE-FACTORY.md#evidence-and-consequences)), the facts it owns, and what it uses. One fact has one owner (A1). Internal structure is not in the contract. It is guidance for the Coder (K12).

**K9. Every operation: what it takes, what it returns, how it fails.** Failures are part of the interface. For each, say when it happens and what the caller sees. An operation that cannot fail says why.

**K10. Invariants for what must always hold.** A Critical component states at least one invariant or `must` constraint. If nothing must hold, it is not Critical, or the contract is unfinished.

**K11. No guesses dressed as facts.** An open question is answered from evidence, or from the user when it is about intent. If the work can go on without the answer, write the assumption down, and both authors see it.

**K12. Guidance is separate, and only the Coder gets it.** Architecture guidance says how to build: the design to prefer, the seam to use, the mistake to avoid, each with its reason. It adds no requirement. It never reaches the Tester, because it would turn a test of behavior into a test of one design.

---

## Governance

**K13. Both authors hold the same contract.** The rendered brief carries a revision, and the revision covers everything except the guidance. The two authors are working to the same contract when their revisions match.

**K14. The Orchestrator challenges the contract at the initial approach,** with the [design passes](REVIEW.md#design-passes) and [challenge lenses](REVIEW.md#challenge-lenses) that fit its risk. The Validator answers each finding: fixed, or refused with the reason. This is the first of the [regular quality check-ins](../SOFTWARE-FACTORY.md#regular-quality-check-ins), not an approval. Work the findings do not touch goes on.

**K15. A change reaches both authors.** Say what changed and why, render it again, and send it to the Coder and the Tester. A test or code derived from the old text is checked against the new one.

**K16. Authors question a contract. They do not repair it.** A gap, a contradiction or an impossible demand goes to the Validator as one concrete question. Building or testing a private reading of it is a defect even when the reading is right.

**K17. Acceptance reads the contract, not the plan.** Every done statement and every `must` constraint gets evidence or is reported as a gap.

---

## The file

`harness/work_contract.py` reads a JSON file, by convention `artifacts/contract.json` in the run.

```json
{
  "schema": "work-contract/1",
  "outcome": "A guest can pay for a stay with a card they saved earlier.",
  "done_when": [
    {"id": "D1", "statement": "A guest with a saved card completes payment without typing a card number."}
  ],
  "out_of_scope": ["Saving a new card"],
  "assumptions": ["Saved cards belong to one guest and are never shared."],
  "questions": [],
  "constraints": [
    {"id": "C1", "severity": "must", "applies_to": ["payments"],
     "rule": "One stay is charged at most once.",
     "violation": "A guest who presses Pay twice sees two charges.",
     "reason": "A double charge is money taken in error."}
  ],
  "components": [
    {"name": "payments", "purpose": "Charges a saved card.", "criticality": "Critical",
     "owns": ["whether a stay is paid"], "uses": ["external:card-processor"],
     "invariants": ["A paid stay has exactly one successful charge."],
     "operations": [
       {"name": "pay", "takes": "stay id, saved card id", "returns": "a receipt",
        "fails": [
          {"when": "the card is declined", "result": "declined, and nothing is charged"},
          {"when": "the processor does not answer", "result": "pending, and a retry never charges twice"}
        ]}
     ]}
  ],
  "guidance": [
    {"advice": "Derive the idempotency key from the stay id.", "reason": "A retry then finds the first charge (A32)."}
  ]
}
```

- `python harness/work_contract.py check FILE` lists every gap it can find.
- `python harness/work_contract.py brief FILE --role coder` renders the contract and the guidance.
- `python harness/work_contract.py brief FILE --role tester` renders the same contract and leaves the guidance out.

`check` reports missing or placeholder text, a fact with two owners, a component nobody defined, components that depend on each other in a circle, an operation that does not say how it fails or gives one failure two results, a constraint without a violation, a Critical component with nothing that must hold, and any question still open. `brief` renders nothing until those are resolved.

It checks that the contract is complete and consistent with itself. It cannot tell whether the contract is what the user wants, whether two names mean one fact, or whether a boundary is missing. The Validator and the Orchestrator judge that.
