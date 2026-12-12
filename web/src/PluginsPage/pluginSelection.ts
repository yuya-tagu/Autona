import React from "react";

// Which plugin the plugins page has open, shared by the sidebar (an item per
// installed plugin, AppShell/Nav.tsx) and the page (index.tsx). Kept in
// memory only: not in the URL, whose query a move to another page keeps. The
// page reads it on mount and follows it while open; the sidebar and the page
// both write it. `listVersion` is bumped when the page read the list again
// (an install, an update, a removal, a dev folder), so the sidebar's own read
// follows.

let selected: string | null = null;
let listVersion = 0;
const listeners = new Set<() => void>();

function emit(): void {
    listeners.forEach((fn) => fn());
}

function subscribe(fn: () => void): () => void {
    listeners.add(fn);
    return () => {
        listeners.delete(fn);
    };
}

export function setPluginSelection(id: string | null): void {
    if (selected !== id) {
        selected = id;
        emit();
    }
}

export function bumpPluginList(): void {
    listVersion += 1;
    emit();
}

export function usePluginSelection(): string | null {
    return React.useSyncExternalStore(subscribe, () => selected);
}

export function usePluginListVersion(): number {
    return React.useSyncExternalStore(subscribe, () => listVersion);
}
