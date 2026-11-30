# Sources, modifications, and license status

## Project-authored Joint implementation

The DASE7506-MP3-joint foundation was developed by this repository's author on another computer and later transferred here for continued development. This includes the original Joint controller, `repair/`, and associated modules and assets. The author clarified this origin on November 30, 2026. The Joint foundation should not be described as a third-party implementation merely because it was imported from another local directory.

`base_sha256` in `provenance/inherited-source.json` records the earlier Joint snapshot. The historical filename and snapshot terminology describe continuity between versions, not a different author. The release includes runtime assets and evaluation records; it is not a complete archive of all development and training on the other computer.

## Separately imported files in `agent/peer_rules/`

During subsequent integration, 21 modules now present in `agent/peer_rules/` were imported and adapted from [Selectoup/dase7506-mp3](https://github.com/Selectoup/dase7506-mp3), supplied as `dase7506-mp3-main.zip`. Their source and adapted hashes were checked against that archive. This notice applies to those specific files, not to authorship of the Joint foundation or the entire project.

Historical source archive SHA-256:

```text
8d10eaa9981fe9d36359deebfb4d2c465554113d5925c8587961cf795507a304
```

Per-file source and adaptation hashes are recorded in `provenance/inherited-source.json`. The main adaptations isolate modules, adjust relative imports, and integrate rule search into the tool-feedback loop. The other project's model weights, predicted answers, and grading references were not copied. The current configuration disables branches such as the prior that depend on that project's weights.

No LICENSE or COPYING file was found in that archive. A GitHub metadata query on November 30, 2026 also returned `license: null` for that repository. The imported files retain their source attribution; no replacement license has been assigned to them. This status concerns the imported component, not the author's ownership of the Joint foundation.

## Development and release preparation

The added integration includes failure-feedback memory, late rule search, unified candidate arbitration, a residual ranker trained with hard negatives, and v25 runtime optimizations. An AI coding assistant was used during development and release preparation. An earlier, separate LoRA approach used DeepSeek-generated training material; its adapters, model, and training examples are not included in this runtime package.

`provenance/runtime-source.json` lists the 86 code and asset files retained from the frozen v25-fast implementation. Their bytes remain unchanged. Five unused experimental modules were excluded. The added `agent/entrypoint.py` and `agent/v25.json` explicitly select the fixed configuration. No additional task-specific training or test answers were embedded. The README's related-work references provide technical context and do not substitute for the file-level source records above.

SQLGlot and psutil are installed through `requirements.txt` and are not vendored in this repository. Obtain the official course framework, databases, task bank, and grading references separately from the course page. This repository does not modify or redistribute them.
