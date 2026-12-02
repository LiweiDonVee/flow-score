# FL Studio autonomous protection

In DSH select **FL Studio 自主保护**, then use **workspace-write** permissions.
Normal task operations work with `ask`; they do not request sandbox escalation.
Read-only remains read-only. Full access does not widen this adapter's task root.

1. Call `workspace_files {"action":"status"}` for the actual task root.
2. Import source files with `{"action":"import","source":"ABSOLUTE.flp"}`.
   The independent copy is under `inputs` and remains read-only.
3. Write a JSON request with `workspace_files` action `write`, path and text.
4. Call `flstudio` with `args`, for example
   `{"args":["project","edit","--input","ROOT/inputs/song.flp","--request","ROOT/edit.json","--output","ROOT/revision-01.flp"]}`.
   Shell syntax, executable/environment selection and raw script execution are unavailable.
5. Render, inspect, create production state and prepare sound-design tasks through
   the same CLI commands. All outputs belong in the returned root. Prefer new FLP
   names and meaningful checkpoints; existing task file changes are versioned.
6. Use `workspace_files` actions `history`, `restore` with a version id, or
   `trash`. Trash addresses individual task artifacts and is recoverable; no
   permanent or recursive delete operation is offered.

The reviewed command surface includes saved project/note/Playlist/Automation,
Sytrus/native plugin design, native render with optional receipts, audio
import/analysis/preview/loudness and sound-design workflows. Use
`production resume` to check a workfile and reuse matched native exports.
Global live APIs, bridge/controller installation, arbitrary session/UI input,
plugin registration and arbitrary Python/PowerShell are deliberately unavailable.
A denied operation is not a request to find another shell tool or subagent preset.

For `design_sound`, give the parent's read-only task/project and creative brief.
The protected child prepares its **own** task in its workspace, then returns its
task/result paths. The parent applies the chosen child result into a new parent
FLP. Children cannot alter parent files or delegate another agent. Each agent has
its own output root; parent `agents` content is read-only to prevent collisions.

`listen_audio` keeps its neutral question/receipt contract. Input manifests and
their addressed audio must be readable project/task artifacts; output_file must
be a new file in this task. Import an external reference first when necessary.

Deliver directly from the task root. `workspace_files` action `export` can request
approval for a specific external destination; only a real `allowed-once` applies
it. `never`, denial, cancellation or unavailable approval leaves it unchanged.
There is no tool to approve oneself or enlarge the workspace. Keep a working
artifact when an external export is unavailable instead of repeating approvals.

The protection is enforced at the tool and trusted CLI file-effect boundaries.
It is not a sandbox for malicious VSTs, hostile native binaries or a compromised
DSH Host. Existing source files are not opened in the unrelated user's FL window.
