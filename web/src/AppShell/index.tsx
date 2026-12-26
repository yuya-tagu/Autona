import React from "react";
import {
    Alert,
    Box,
    Button,
    Divider,
    Drawer,
    IconButton,
    Snackbar,
    useMediaQuery,
} from "@mui/material";
import CloseIcon from "@mui/icons-material/Close";
import {ThemeProvider, useTheme} from "@mui/material/styles";
import {useSearchParams} from "react-router-dom";
import i18n from "../i18n/config";
import {DARK_TOKENS, themeBeside} from "../themes";
import {PanelShellContext} from "../PanelShell/context";
import {PanelContent, usePanelShellSetup} from "../PanelShell";
import {navigateToPanel} from "../PanelShell/hostApi";
import {useShellAccess} from "../PanelShell/useShellAccess";
import {Header} from "./Header";
import {useTournamentInfo} from "./useTournamentInfo";
import {Nav} from "./Nav";
import {usePluginNavItems} from "./usePluginNavItems";
import {Footer, StatusLine} from "./Footer";
import {iconUrl} from "./navTable";
import {SIDEBAR_WIDTH, Tell} from "./parts";

// The AppShell (ADR-005 S-final SF-5a-3), routed at /web/app/:panel: the
// panel's page (the same page /web/:panel shows bare, PanelContent) inside
// the main window's frame -- the sidebar's header (the collapse button), its
// navigation and its footer (Help & Settings, what the app is busy with).
// The tournament, the game, the battle format and the modded content switch
// are the Setup page's. Everything goes through /api/v1 and the shell
// requests. It is the desktop's whole window since SF-5b-3 (the shared view
// opens /web/app/<panel>; the Qt sidebar, menus and status bar went).
//
// Widths: the sidebar is 196 px (the Qt one's), beside the page; the page
// keeps the whole height (the panels' two-pane layouts take 100vh), and its
// breakpoints move by the sidebar's width (themes.js's themeBeside), so its
// layout follows the width it has. Hidden (the collapse button), a small
// button at the top left brings it back, and the status is a small box at
// the bottom left. Below 600 px the sidebar is a drawer over the page,
// opened from a row above it, and the status a line below it.
//
// Two things are kept in the URL's query, replaced (no history entry, no
// load), so that the page loaded again finds them -- the desktop's view
// reads them back and puts them into its next load of its own
// (src/AutonaWebPanelHost.py: AppPanelOf / PanelPath), the window keeps the
// first between launches -- and a browser's reload as well:
// - nav=collapsed: the sidebar hidden (SF-5b-3);
// - told=<revision>: the tournament load failure told last, so an AppShell
//   mounted again (a page discarded and loaded again, a load the view makes
//   again) does not tell it twice (SF-5b-2's notice).
export const NAV_QUERY = "nav";
export const NAV_COLLAPSED = "collapsed";
export const TOLD_QUERY = "told";

// The page the notice's button opens shows its URL field once its reads are
// in: try for a few seconds, and leave the focus alone if the operator has
// put it somewhere meanwhile.
function focusTournamentUrl(tries = 30) {
    const field = document.querySelector<HTMLElement>(
        "[data-testid=setup-tournament-url]");
    if (field) {
        field.focus();
    } else if (tries > 0 && document.activeElement
               && (document.activeElement === document.body
                   || document.activeElement.closest("[role=alert]"))) {
        setTimeout(() => focusTournamentUrl(tries - 1), 100);
    }
}

function toldIn(params: URLSearchParams): number | null {
    const value = params.get(TOLD_QUERY);
    return value !== null && /^[0-9]{1,15}$/.test(value) ? Number(value) : null;
}

interface Notice {
    message: string;
    severity: "error" | "info";
    key: number;
}

function Sidebar({panel, go, tell, shellAccess, onCollapse,
                  collapseRef, withStatus}: {
    panel: string;
    go: (panel: string) => void;
    tell: Tell;
    shellAccess: ReturnType<typeof useShellAccess>;
    onCollapse: () => void;
    collapseRef: React.Ref<HTMLButtonElement>;
    withStatus: boolean;
}) {
    const plugins = usePluginNavItems(shellAccess.access === "shell");
    return (
        <Box component="aside" aria-label={i18n.t("app_sidebar")}
             data-testid="app-sidebar"
             sx={{width: SIDEBAR_WIDTH, height: "100%",
                  display: "flex", flexDirection: "column",
                  bgcolor: DARK_TOKENS.bgSecondary,
                  borderRight: "1px solid", borderColor: "divider"}}>
            <Header go={go} onCollapse={onCollapse}
                    collapseRef={collapseRef}/>
            <Divider/>
            <Nav panel={panel} go={go} plugins={plugins}/>
            <Divider/>
            <Footer access={shellAccess.access} retry={shellAccess.retry}
                    go={go} tell={tell} withStatus={withStatus}/>
        </Box>
    );
}

// Shows the sidebar (the drawer's, the hidden one's): the header's hide
// button's panel, its arrow the other way.
function ShowSidebarGlyph() {
    return (
        <Box component="img" src={iconUrl("sidebar_show.svg")} alt=""
             sx={{width: 22, height: 22}}/>
    );
}

export default function AppShell() {
    const value = usePanelShellSetup();
    const theme = useTheme();
    // The page's theme beside the sidebar: its breakpoints moved by it.
    const besideTheme = React.useMemo(() => themeBeside(SIDEBAR_WIDTH), []);
    const narrow = useMediaQuery(theme.breakpoints.down("sm"), {noSsr: true});
    const [searchParams, setSearchParams] = useSearchParams();
    // The URL's query, replaced: the router's location (and the desktop's
    // view's URL) follows at once.
    const setQuery = React.useCallback(
        (name: string, value: string | null) => {
            setSearchParams((current) => {
                const next = new URLSearchParams(current);
                if (value === null) {
                    next.delete(name);
                } else {
                    next.set(name, value);
                }
                return next;
            }, {replace: true});
        }, [setSearchParams]);
    const collapsed = searchParams.get(NAV_QUERY) === NAV_COLLAPSED;
    const setCollapsed = React.useCallback(
        (hidden: boolean) => setQuery(NAV_QUERY, hidden ? NAV_COLLAPSED : null),
        [setQuery]);
    const [drawer, setDrawer] = React.useState(false);
    const [notice, setNotice] = React.useState<Notice | null>(null);
    // Whether this is the desktop's own window (the shell request's ticket
    // read): the Help menu's shell requests.
    const shellAccess = useShellAccess({withToken: false});

    // Its own snackbar: the page inside may have its own (FeedbackProvider
    // is one per document, and the page's goes with it).
    const tell: Tell = React.useCallback((message, severity = "error") => {
        setNotice({message, severity, key: Date.now()});
    }, []);

    const go = React.useCallback((panel: string) => {
        setDrawer(false);
        navigateToPanel(panel);
    }, []);

    // A tournament load that failed (L2) is told here, once per revision --
    // at launch (the restore), from another panel, from anywhere -- in its
    // own notice (a button to the Setup page, kept until closed). Not told on
    // the Setup page, whose tournament card says it (not marked told: it is
    // told once the operator leaves the page). The revision told last starts
    // from the URL's told= and is put back there (see TOLD_QUERY).
    const tournament = useTournamentInfo();
    const {status: loadStatus, revision: loadRevision} = tournament.load;
    const [loadNotice, setLoadNotice] = React.useState<number | null>(null);
    const [toldAtMount] = React.useState(() => toldIn(searchParams));
    const told = React.useRef<number | null>(toldAtMount);
    const markTold = React.useCallback((revision: number) => {
        told.current = revision;
        setQuery(TOLD_QUERY, String(revision));
    }, [setQuery]);
    const panelName = value.panel;
    React.useEffect(() => {
        if (loadStatus !== "error" || told.current === loadRevision) {
            return;
        }
        if (panelName === "setup") {
            return;
        }
        markTold(loadRevision);
        setLoadNotice(Date.now());
    }, [loadStatus, loadRevision, panelName, markTold]);
    // On the Setup page (however it was reached: the header, the nav) the
    // card says it: the notice goes.
    React.useEffect(() => {
        if (panelName === "setup") {
            setLoadNotice(null);
        }
    }, [panelName]);

    // Hidden or back, the focus goes to the button that undoes it. (The
    // drawer gives it back to its opener when it closes.)
    const collapseButton = React.useRef<HTMLButtonElement>(null);
    const reopenButton = React.useRef<HTMLButtonElement>(null);
    const focusNext = React.useRef<"reopen" | "collapse" | null>(null);
    React.useEffect(() => {
        const next = focusNext.current;
        focusNext.current = null;
        if (next === "reopen") {
            reopenButton.current?.focus();
        } else if (next === "collapse") {
            collapseButton.current?.focus();
        }
    }, [collapsed]);

    const beside = !narrow && !collapsed;
    const sidebar = (
        <Sidebar panel={value.panel} go={go} tell={tell}
                 shellAccess={shellAccess}
                 collapseRef={collapseButton}
                 withStatus={beside}
                 onCollapse={() => {
                     if (narrow) {
                         setDrawer(false);
                     } else {
                         focusNext.current = "reopen";
                         setCollapsed(true);
                     }
                 }}/>
    );

    return (
        <PanelShellContext.Provider value={value}>
            <Box sx={{display: "flex", minHeight: "100vh",
                      bgcolor: "background.default"}}>
                {beside && (
                    <Box sx={{flexShrink: 0, position: "sticky", top: 0,
                              alignSelf: "flex-start", height: "100vh"}}>
                        {sidebar}
                    </Box>
                )}
                {narrow && (
                    <Drawer open={drawer} onClose={() => setDrawer(false)}
                            ModalProps={{keepMounted: true}}>
                        {sidebar}
                    </Drawer>
                )}
                {/* Told to the page: the bar over it, and the room the
                    button over its top left corner takes. */}
                <Box data-testid="app-content"
                     sx={{flex: 1, minWidth: 0, display: "flex",
                          flexDirection: "column",
                          "--app-top-bar": narrow ? "44px" : "0px",
                          "--app-corner": !narrow && collapsed ? "36px" : "0px"}}>
                    {narrow && (
                        <Box sx={(t) => ({
                            position: "sticky", top: 0,
                            zIndex: t.zIndex.appBar,
                            display: "flex", alignItems: "center",
                            minHeight: 44, px: 0.75,
                            bgcolor: DARK_TOKENS.bgSecondary,
                            borderBottom: "1px solid", borderColor: "divider",
                        })}>
                            <IconButton
                                onClick={() => setDrawer(true)}
                                aria-label={i18n.t("app_show_sidebar")}
                                title={i18n.t("app_show_sidebar")}
                                sx={{width: 34, height: 34, borderRadius: "6px"}}
                            >
                                <ShowSidebarGlyph/>
                            </IconButton>
                        </Box>
                    )}
                    <Box sx={{flex: 1, minWidth: 0}}>
                        {/* Always the provider (only its theme changes):
                            the page is not mounted again on a collapse. */}
                        <ThemeProvider theme={beside ? besideTheme : theme}>
                            <PanelContent panel={value.panel}/>
                        </ThemeProvider>
                    </Box>
                    {narrow && <StatusLine place="bar"/>}
                </Box>
            </Box>
            {!narrow && collapsed && (
                <>
                    <IconButton
                        ref={reopenButton}
                        onClick={() => {
                            focusNext.current = "collapse";
                            setCollapsed(false);
                        }}
                        aria-label={i18n.t("app_show_sidebar")}
                        title={i18n.t("app_show_sidebar")}
                        sx={(t) => ({
                            position: "fixed", top: 6, left: 6,
                            zIndex: t.zIndex.appBar,
                            width: 34, height: 34, borderRadius: "6px",
                            bgcolor: DARK_TOKENS.bgTertiary,
                            border: "1px solid", borderColor: "divider",
                            "&:hover": {bgcolor: DARK_TOKENS.bgQuaternary},
                        })}
                    >
                        <ShowSidebarGlyph/>
                    </IconButton>
                    <StatusLine place="corner"/>
                </>
            )}
            <Snackbar
                key={loadNotice ?? 0}
                open={loadNotice !== null}
                // Kept until closed (a button on it): no timeout, and a click
                // elsewhere does not close it.
                anchorOrigin={{vertical: "top", horizontal: "center"}}
            >
                <Alert severity="error" variant="filled"
                       action={(
                           <>
                               <Button color="inherit" size="small"
                                       sx={{whiteSpace: "nowrap"}}
                                       onClick={() => {
                                           setLoadNotice(null);
                                           go("setup");
                                           setTimeout(focusTournamentUrl, 0);
                                       }}>
                                   {i18n.t("app_set_tournament")}
                               </Button>
                               <IconButton color="inherit" size="small"
                                           aria-label="Close"
                                           onClick={() => setLoadNotice(null)}>
                                   <CloseIcon fontSize="small"/>
                               </IconButton>
                           </>
                       )}>
                    {i18n.t("app_tournament_load_failed")}
                </Alert>
            </Snackbar>
            <Snackbar
                key={notice?.key}
                open={notice !== null}
                autoHideDuration={6000}
                onClose={(_event, reason) => {
                    if (reason !== "clickaway") {
                        setNotice(null);
                    }
                }}
                anchorOrigin={{vertical: "bottom", horizontal: "center"}}
                // Over a page's own bar while it is at the bottom (SCORE's in
                // a narrow window), which stands on the window's status line.
                sx={{mb: "calc(var(--page-bar-height, 0px) + "
                    + "var(--app-status-bar, 0px))"}}
            >
                {notice ? (
                    <Alert severity={notice.severity} variant="filled"
                           onClose={() => setNotice(null)}>
                        {notice.message}
                    </Alert>
                ) : undefined}
            </Snackbar>
        </PanelShellContext.Provider>
    );
}
