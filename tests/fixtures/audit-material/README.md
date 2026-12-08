# Section material fixture

`OperatorIdeals.A1.json` is the unedited output of

```
python3 .github/scripts/gen_goals.py --material OperatorIdeals.A1
```

in a TauCetiRoadmap checkout at `9e8505a632e5b2bd2a8c59118d00b12ec08ac30e`, the commit that adds
`--material` (TauCetiRoadmap#4723). `OperatorIdeals` is a roadmap nested in the `OperatorTheory`
area, so its `section.focus` is `OperatorTheory` while `roadmap.path` is
`TauCetiRoadmap/OperatorTheory/OperatorIdeals`. Tests read it as published, and for the end-to-end
run replace only `roadmap_commit` with a commit of their own roadmap repository; the fingerprint
does not cover it.
