# Spellbook TODO

- [x] Extract the refactor rules into a separate skill
- [ ] Find which skills need optimizing, and optimize them
- [ ] Review the catalog skills: put the copied Matt Pocock skills (github.com/mattpocock/skills) in a versioned `matt` plugin (`matt:wait-what`) with a provenance file (repo, pinned commit, patches); move a skill into the core only after substantial rewrite; remove find-skills completely (skill, manifests, pins); organize the rest
- [ ] Update impeccable 4.5.2 to 4.13.14 via its Claude plugin (pbakaus/impeccable); install it only for the personal account in a new design harness and in the full harness
- [ ] Create spell:load-skill: in a harness without a skill (e.g. work-dev), load it on demand from the global catalog (e.g. impeccable plus related UI skills for a UI task); bundles by task type, allowlist, user confirmation for skills that ship executables
- [ ] Improve the README text: catalog/skills/README.md, catalog/{settings,plugins,hooks,rules}/README.md, engine/vendors/README.md, root README.md
- [ ] Support global or per-project install: replace hardcoded ~/.spellbook paths (~30 versioned files) with a resolved install root
