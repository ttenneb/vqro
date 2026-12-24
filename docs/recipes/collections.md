# Organize existing agents in a Stack

These commands change workspace organization only. They never launch a shell or agent, send input, stop/forget a program, or change focus. Use an existing layout containing an ordinary tab group and existing agent resources with one exact view binding each. The example IDs below must be replaced by your observed IDs.

## Create

```sh
vqro run collections.create '{"layout":"main","title":"Workers","agents":["r2","r3"]}'
```

The result includes `stack_id`. One transaction adds the Stack to the existing ordinary tab group, retaining its active selection. Entries start folded using existing presentation defaults. Undo restores the prior layout and binding metadata.

An identical title already present in that layout **refuses without writing**. Use the exact `stack_id`/`layout` returned in refusal data for the existing Stack, or choose a different title; this makes a repeated create safe rather than duplicating organization. Unknown, duplicate, observed-ended/stale agents and missing/ambiguous views also refuse before any mutation, with a structured display-only `next` action. No native effect is retried.

## Rename

Use the exact `stack_id` returned above:

```sh
vqro run collections.rename '{"stack_id":"collection-EXACT-ID","title":"Review"}'
```

If an ID appears in more than one layout, provide the exact existing occurrence in `context` (including its layout/version), rather than guessing which one. Titles must be nonempty printable plain text, at most 128 UTF-8 bytes. Rename changes the Stack title and, when its containing tab still has the same old title, that tab's title in the same transaction. A custom tab title is left alone. Undo restores both matching titles. The same current title is an observed no-op. Supplied stale versions refuse.

## Remove from collection…

Use the existing Stack child's menu. A live or unavailable program gets an explanation above both buttons, with Cancel initially selected: keep it running and remove only this child from the collection. No stop, send, view deletion, resource forget, archive or sibling removal occurs. The confirmation is bound to the captured layout/entry/view identities; a changed binding requires a fresh selection.

Removing the final child leaves the existing tabs-owned empty placeholder, never a replacement shell or a new UI surface. Undo restores the exact occurrence; other references and retained metadata remain intact. If the trusted placeholder is unavailable or modified, removal refuses rather than replacing user content.
