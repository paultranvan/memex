# memex — the role of each agent

Three agent roles maintain the wiki: the **archivist**, the **weaver** and the **curator**. A fourth,
the **reviewer**, can answer the curator in your place for what is harmless. This page shows who does what. The reasons behind each choice are in
[ARCHITECTURE.md](ARCHITECTURE.md#6-the-three-agents).

```mermaid
flowchart TB
    S["Your sessions<br/>Claude Code, Codex, Hermes"]
    SW["Sweeper<br/>no model"]

    subgraph server["Server"]
        A["Archivist<br/>integrates each session"]
        WV["Weaver<br/>links the pages<br/>after each run"]
        C["Curator<br/>tightens, checks the links<br/>every week"]
        R["Reviewer (optional)<br/>anything lost? anything new?"]
        Y{"You approve<br/>or reject"}
        W[("Wiki<br/>git repository")]
    end

    H["Session-start hook<br/>no model"]
    N["Your next session<br/>starts with the project page"]

    S --> SW
    SW -- "segments" --> A
    A -- "one commit per session" --> W
    WV -- "links, concept pages" --> W
    C -- "review" --> R
    R -- "nothing lost, nothing new" --> W
    R -- "the rest" --> Y
    Y -- "approved actions" --> W
    W -- "project page" --> H
    H --> N
```

## The three roles

| | Archivist | Weaver | Curator |
|---|---|---|---|
| Job | Keeps what a session decided or learned, and files it in the right pages | Links pages that mention each other, writes the pages of cross-cutting concepts | Merges duplicates, condenses long pages, fixes stale content, checks the links |
| Runs | On every session that arrives | After the archivist, when there are leads to follow | Every week (Sunday 05:00 by default) |
| Agent calls | `extract` (no tools, returns JSON), then `integrate` (reads and writes) | `weave` (reads and writes) | `diagnose` (read-only), `links` (read-only, one call per folder), `apply` (reads and writes, one call per action) |
| May | Add pages, complete existing ones, add a decision record | Wrap words in `[[…]]`, add a "See also" section, create pages in `Concepts/`, fix a broken link | Modify, merge, move, delete pages. A `link` action may change links only. A `retire` action names a decision record that no longer holds: the code, not the model, then sets its status |
| May not | Delete or rename a page, rewrite an existing decision record (it may only mark it superseded), write in `Concepts/` | Change a word of the text, delete a page, remove or redirect a working link, touch a decision record | Change the text of a decision record |
| Applied | Directly | Directly | Only after you approve, action by action |
| Prompts | `extract.md`, `integrate.md` | `weave.md` | `curate-diagnose.md`, `curate-links.md`, `curate-apply.md` |

The archivist and the weaver only add, so they run unattended. The curator can remove, so nothing
it proposes reaches the wiki before you answer the review, or before the reviewer does.

## The reviewer

Off by default (`MEMEX_REVIEWER=1` turns it on). For each action of the curator, read from its own
commit:

| Action | What happens |
|---|---|
| `link` | Applied: the guardrails already check that not a single other word changed |
| `condense`, `move`, `fix` | First without a model: dates, numbers, addresses, code, paths and proper names that were in the pages and are nowhere in the wiki any more, or that are in the pages and were nowhere before. None: the model answers the two questions, what was lost and what is new. Two empty lists: applied. Anything else: yours |
| `merge`, `delete` | Yours (`MEMEX_REVIEWER_ASK`) |
| `retire` | Yours, whatever the settings: whether a decision still holds is not a matter of lost or added words |
| Questions | Yours: facts that only you know |

The reviewer never sees why the curator wanted the change, since a reason invites agreement. It reads
(`read` level) and changes nothing. It does not decide what goes to you: the rules above do. An
answer that is missing, incomplete, or that does not report having read every page goes to you. What
it applied is told afterwards, and `memex server undo <commit>` takes it back.

## Deciding in your place: the log

Every decision an agent takes in your place is in `state/decisions.jsonl`: what was integrated, left
out, held, applied, refused, undone, and why. The program writes it, not the model. An entry comes
before the action: when it cannot be written, nothing is done. Each line carries the digest of the
previous one. `memex server log` shows it (`--held`, `--actor`, `--since 7d`, `--verify`, `--all` for
the other machines).

## What they have in common

- **A disposable working copy.** An agent writes in a git working copy created for the call, never
  in the wiki itself.
- **Guardrails on the diff.** The code compares what the agent changed with what its role allows
  (the "May" and "May not" rows above). A change out of scope is reverted or fails the call. The
  archivist and the weaver then get one more attempt, with the list of faults; a curator action
  that fails is left out of the review. The archivist is also sent back, once, when it leaves a
  living page over its limit and longer than it found it; what it hands in then is taken as it is.
- **Reserved files.** `index.md`, `log.md` and `Journal/` are written by the code, and `AGENTS.md`
  by you. An agent's change there is reverted.
- **A sandbox.** When bubblewrap is available, each call runs with the system read-only, apart
  from its working copy and the harness's own state.
- **The same conventions.** Every call that reads or writes the wiki receives the wiki's
  `AGENTS.md`, which you can edit from Obsidian.
- **One writer at a time.** A single lock covers the roles and your approvals. With several machines
  on the same wiki, the first one to publish wins and the other starts again
  ([ARCHITECTURE.md](ARCHITECTURE.md#several-trusted-machines)).

## What is not an agent

The model writes pages and nothing else. Everything below is plain code, with no model call:

| Part | What it does |
|---|---|
| Sweeper | On your machine, turns a finished session into a segment (your messages and the agent's final answers) and redacts secrets before anything leaves |
| Triage | A session in which you wrote almost nothing costs no agent call: one line in the journal |
| Bookkeeping | Index, journal, `log.md`, sources and dates in the page headers, commits and merges |
| Check (`memex server lint`) | Broken links, orphan pages, pages over their limit, titles mentioned without a link, concepts shared by several folders. It gives the weaver its leads and the curator its report |
| Session-start hook | Puts the project's page into a new session, with the list of the pages linked with it |
