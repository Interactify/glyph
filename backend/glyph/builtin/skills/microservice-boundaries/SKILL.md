---
name: Component boundaries
description: How to work inside a component boundary — read its contract, stay in your own paths, and report a missing interface instead of reaching across.
---
A project is built from a FLAT set of components. Each has one purpose, the directories it owns, and a public interface. There are no sub-components: a component that outgrows itself splits into two siblings.

This is about modularity, not deployment. A component is a bounded part of the codebase; whether it ever becomes a separate process or service is an unrelated decision.

## When a task is assigned to a component

1. **Your paths are the ones you were given.** You may create and edit anything there. Paths no component owns are also fine. Files belonging to another component are not — the task fails its gate if the commit touches them, whichever tool made the change.
2. **Use a neighbour through its interface only.** The components you may depend on were handed to you with the task, with their public symbols. That is everything you need; do not open their internals to "check how it works".
3. **A missing interface is a finding, not an obstacle.** If a neighbour's contract does not expose what you need, say so plainly in your final message and stop. Someone will widen that contract deliberately. Working around it by reaching in is the one failure this whole layer exists to prevent.
4. **Never widen your own scope.** If the task genuinely spans several components, that is a planning decision, made when the tree was written and reviewed by the user — not something to decide mid-task.

## When designing the boundaries

1. Split by **what changes together**, not by nouns. Ask what a typical change touches; things that always change together belong in one component.
2. One purpose each. If describing it needs an "and", it is two.
3. Prefer too few over too many. Merging two components later is trivial; splitting one that already has three consumers is not.
4. Shared types and helpers go in a single small `kernel` component that everything may read. Watch it: if it keeps growing, the split is in the wrong place.
5. A component should fit in one context window. That is the whole point, and it is also the signal to split.
