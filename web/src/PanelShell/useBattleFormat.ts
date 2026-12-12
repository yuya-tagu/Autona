import React from "react";
import socketConnection from "../websocketConnection";
import {getWithRetry} from "./requests";
import {useDocumentVisibility} from "./useDocumentVisibility";

// GET /api/v1/battle-format: the format in force and the board it shows
// (singles 1, team 2, crew 3).
export interface BattleFormat {
    format: string;
    board: number;
}

// The battle format in force, for a page whose OBS URL follows it (team and
// crew are other boards: ?scoreboardNumber=). Read on mount, on each Socket.IO
// `battle_format` notice (the header's switch is on this same page, so no
// focus or visibility change comes with it), and when the page is shown again
// or its window has the focus back (a notice missed while the connection was
// down). null until a read succeeds -- callers show board 1's URL then; a
// failed read keeps what was read before.
export function useBattleFormat(): BattleFormat | null {
    const [format, setFormat] = React.useState<BattleFormat | null>(null);
    const [reads, setReads] = React.useState(0);
    const {reveals} = useDocumentVisibility();
    const reread = React.useCallback(() => setReads((count) => count + 1), []);

    React.useEffect(() => {
        const socket = socketConnection.instance();
        socket.on("battle_format", reread);
        // A notice missed while the connection was down: read again on reconnect.
        socket.on("connect", reread);
        window.addEventListener("focus", reread);
        return () => {
            socket.off("battle_format", reread);
            socket.off("connect", reread);
            window.removeEventListener("focus", reread);
        };
    }, [reread]);

    React.useEffect(() => {
        let live = true;
        getWithRetry<{ok: boolean; data?: BattleFormat}>(
            "/api/v1/battle-format", () => live).then((body) => {
            if (live && body.data) {
                setFormat(body.data);
            }
        }, (error) => {
            if (live) {
                console.error(error);
            }
        });
        return () => {
            live = false;
        };
    }, [reads, reveals]);

    return format;
}
