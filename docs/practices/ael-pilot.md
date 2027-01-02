# Optional AEL static check

AEL can map a small set of architect-owned dependency rules to code and detect
changes to bound verifier symbols. It does not run those verifiers, prove that
they would catch incorrect behavior, or establish intent. Use Rule Review and
the independent Factory Tester/Validator evidence as before.

Run the script from the **trusted Validator/Factory checkout**, against a fresh
disposable candidate checkout, not a live Coder tree. The Validator supplies both
immutable SHAs, chooses an owner-reviewed base containing the model and lock,
and supplies a separately provisioned AEL 0.2.0 executable. Keep the tool outside
the candidate. Use an isolated check workspace with no credentials or network.
Do not run candidate hooks, install from candidate manifests, or use AEL
`--yes`, `lock`, or model-generation commands in this check.

    python3 scripts/check_ael.py --binary /path/to/ael --repo /path/to/candidate \
      --base BASE_SHA --head CANDIDATE_SHA

Exit 0 is scoped static evidence only. Exit 1 or 3 is a static finding or
model change; 2 means incomplete; 4 means not configured, not pass.
Changes to the model/lock are reviewed with the owner separately before the
Validator advances the trusted base. Do not make this a second authority for
the rules: cite the governing rule with each narrow mapping. No default gate,
dependency, or redistribution is introduced by the pilot.
