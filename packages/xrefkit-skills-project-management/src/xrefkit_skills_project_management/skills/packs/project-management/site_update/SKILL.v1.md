---
schema_version: 1
skill_id: site_update
xid: 7A45CC3892E1
summary: Draft and validate linked Japanese and English Site changes offline.
applies_when:
  - A reviewed audience action changes and the explanation report identifies Site sources.
exclusions:
  - Launching software, editing live sources, releasing, approving or publishing.
inputs:
  - Revision, feature and requirement XIDs, audience, versions, actions and validation references.
  - Site coverage with language, source, channel reason, command and diagram for each edit.
  - Project manifest, original SHA-256 values, replacement text and independent evidence verifier.
outputs:
  - Temporary source tree, local preview, validation result and separate evidence references for each status.
criteria:
  - id: traceability
    statement: Each changed action is traceable in both languages.
    verification: Compare both drafts and diagrams with the linked report and source digests.
  - id: offline_preview
    statement: The preview matches the staged sources and local links resolve.
    verification: Check the staged manifest against the preview with the Site builder and compare original hashes.
  - id: evidence
    statement: Every positive status has independent evidence.
    verification: Match launch to command and version, release to version and human publication receipt to the reviewed output.
knowledge_needs: []
control_refs: []
---
<!-- xid: 7A45CC3892E1 -->
<a id="xid-7A45CC3892E1"></a>

# Skill: site_update

1. Record draft, launch verification and final review as separate work items.
   Check the registered definition digest and report revision. Return any missing
   link, conflicting action or unsupported channel choice to the report recipient.
2. Draft independently of launch. Compare each original digest, then stage the
   localized text, command and diagram together in a temporary copy. For a
   ROOT-only startup, remove Host from the example and the diagram inputs.
3. Build and check the offline preview. Stop on redirected paths, stale sources,
   broken links or missing output. Log the source and preview locations, checks,
   unresolved questions and risks for independent review.
4. Final review depends on both the draft and verified launch of the exact
   command at the target version. Record release availability separately.
   Only a verified human publication receipt supports a publication claim.
   Hand the preview and outstanding evidence requests to the assigned reviewer.
   Never publish or change the original Site.
