<!-- xid: 9917A43EECCA -->
<a id="xid-9917A43EECCA"></a>

# Stage evaluation methods

Use this Skill reference to instantiate one method for each applicable viewpoint at the selected stage. The method and evidence describe the evaluated artifact.

```json
{
  "test_design": [
    {
      "id": "test_design",
      "method": "Check boundaries, exceptional paths, and the independence of the expected result from the implementation.",
      "evidence_required": "Case matrix, preconditions and independently derived expected outcomes."
    }
  ],
  "test_implementation": [
    {
      "id": "test_implementation",
      "method": "Introduce a known incorrect outcome in an isolated fixture and verify that the assertion detects it.",
      "evidence_required": "Fixture, assertion and captured rejection of the incorrect outcome."
    }
  ],
  "test_results": [
    {
      "id": "test_results",
      "method": "Compare the observed outputs for all applicable cases with independently determined expectations.",
      "evidence_required": "Build, environment, case IDs, expected and actual values, and unexecuted cases."
    }
  ],
  "implementation": [
    {
      "id": "manufacturing_test_review",
      "method": "Review the affected implementation paths and the manufacturing tests that exercise each required behavior.",
      "evidence_required": "Implementation revision, trace from impacted paths to tests, and observed manufacturing test outcomes."
    }
  ]
}
```
