import React from "react";
import {httpPluginsApi} from "../PluginsPage/pluginsApi";
import {PluginListItem} from "../PluginsPage/pluginTypes";
import {usePluginListVersion} from "../PluginsPage/pluginSelection";
import {useDocumentVisibility} from "../PanelShell/useDocumentVisibility";

// The installed plugins the sidebar lists under "Plugins" (one item each),
// only in the desktop's shared view (the page's detail is SHELL). The built-in
// one is the archive clipper, which has its own fixed item. Read on mount,
// when the window has the focus back, when the page is shown again, and when
// the plugins page read its list again; a failed read (403, down) is silent:
// before any read the fixed items stand alone, after one its rows stay.
export function usePluginNavItems(shell: boolean): PluginListItem[] {
    const [rows, setRows] = React.useState<PluginListItem[]>([]);
    const [focuses, setFocuses] = React.useState(0);
    const {reveals} = useDocumentVisibility();
    const version = usePluginListVersion();

    React.useEffect(() => {
        const onFocus = () => setFocuses((count) => count + 1);
        window.addEventListener("focus", onFocus);
        return () => window.removeEventListener("focus", onFocus);
    }, []);

    React.useEffect(() => {
        if (!shell) {
            setRows((prev) => (prev.length ? [] : prev));
            return undefined;
        }
        let live = true;
        httpPluginsApi.list().then((list) => {
            if (live) {
                setRows(list.filter((row) => row.badge !== "builtin"));
            }
        }, () => {
            // A failed re-read keeps what was read (no blink on a passing
            // error); before any read the fixed items stand alone.
        });
        return () => {
            live = false;
        };
    }, [shell, focuses, reveals, version]);

    return rows;
}
