# Report declared dependency direction

Use a trusted Factory installation and an independently reviewed layer
declaration outside the target Git repository. The command reads exact Git
objects and never runs target code, changes repository policy, or labels data.

    factory arch-layer-scan --repo "$REPO" --base "$BASE" --head "$HEAD" \
      --declaration "$DECLARATION" --declaration-sha256 "$PIN"

For example, an explicitly reviewed declaration could be:

    {
      "schema":"factory-layer-direction/1",
      "revision":"r1",
      "layers":[
        {"id":"adapters","paths":["src/adapters/"]},
        {"id":"usecases","paths":["src/work/","src/ports/"]},
        {"id":"core","paths":["src/domain/"]}
      ]
    }

These are illustrative paths, not a policy recommendation for any real repo.
Order is outer to inner. Identical or inward dependency direction is not
forbidden by this particular rule; outward direction is declared forbidden.
The interface of an inward-owned port belongs with that owner, not its
concrete adapter. Type-only imports are lexical dependencies too.
Selectors are exact relative paths or trailing-slash directory prefixes, and
must not overlap. Unmapped and unsupported code remains unknown.

For example, if `src/domain/cue.ts` imports `../adapters/bell.js`, the scanner
keeps the outward path finding and its occurrences. JavaScript is outside
the scan, so the edge has status `unknown_target_role` and the importer is
partial. If this replaces an import of `../adapters/bell.ts`, the old
relationship shows `coverage_lost` and the new one is `candidate_only`.

The scanner compiles this declaration into existing forbidden-dependency
rules, runs the existing lexical scanner on each exact revision once, and
retains its original reports. Layer coverage separately describes observed
source and target roles, exact relative tree paths, heuristic resolution,
unknown targets, and incomplete scope; it is not runtime purity or a
human-verified defect. The original differential counts occurrences and
distinguishes inherited, new, worsened, coverage-lost, and ambiguous moves.
New exact matches are for review, not proof of authorship or a training label.

For a policy-only observation, give the same exact commit as base and head
and also pass --base-declaration and --base-declaration-sha256 for the
different declaration. Policy and code changes cannot be combined. Both
declaration and generated rule bytes are pinned, but a digest does not prove
who approved the declaration. No policy is installed, no CI is changed, and
no action (including refactor or feedback mutation) is authorized by the report.
