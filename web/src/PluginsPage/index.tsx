import React from "react";
import {
    Alert,
    Avatar,
    Box,
    Button,
    Chip,
    CircularProgress,
    Stack,
    Typography,
} from "@mui/material";
import i18n from "../i18n/config";
import {FeedbackProvider, showSnackbar} from "../ScoreboardPage/Feedback";
import {usePanelShell} from "../PanelShell/context";
import {useShellAccess} from "../PanelShell/useShellAccess";
import {CardFrame, GuideFrame, Note} from "../GuidePages/parts";
import {
    PluginsApi,
    UPDATE_CHECK_REPOLLS,
    UPDATE_CHECK_REPOLL_MS,
    httpPluginsApi,
} from "./pluginsApi";
import {PluginListItem, UpdateCheck} from "./pluginTypes";
import {
    pluginText,
    sizeLabel,
    startedText,
    versionLabel,
} from "./pluginText";
import PluginDetailView from "./PluginDetailView";
import DevSection from "./DevSection";
import InstallSection, {useInstallFlow} from "./InstallSection";
import PluginBrowse from "./PluginBrowse";
import {
    bumpPluginList,
    setPluginSelection,
    usePluginSelection,
} from "./pluginSelection";

// The generic page "Plugins" (ADR-009 D4): the list of what is installed and,
// for the one chosen, its settings, jobs, runs, logs and artifacts. The list
// is THIS_PC (it reads anywhere); everything else is SHELL, so in a browser
// the page only lists (and only on this PC: the list is THIS_PC).

function PluginsContent({api}: {api: PluginsApi}) {
    const {language} = usePanelShell();
    const {access, retry} = useShellAccess({withToken: false});
    const shell = access === "shell";
    const [list, setList] = React.useState<PluginListItem[] | null>(null);
    const [failed, setFailed] = React.useState(false);
    // The open plugin is the store's (the sidebar's plugin items write it
    // too); one the list does not have (removed) goes back to none.
    const selected = usePluginSelection();
    const setSelected = setPluginSelection;

    // The update check (P6): the page's own read of it, once on opening and
    // again on the button (force). A failed automatic check stays silent.
    const [updates, setUpdates] = React.useState<UpdateCheck | null>(null);
    const [checking, setChecking] = React.useState(false);
    // Bumped when an install / update ended: the open detail reads again.
    const [reloadKey, setReloadKey] = React.useState(0);
    const alive = React.useRef(true);
    // The re-ask while the host is still reading (checking: true), and the
    // generation that drops an older chain's answers once a new check began.
    const pollTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
    const checkGeneration = React.useRef(0);
    React.useEffect(() => () => {
        alive.current = false;
        if (pollTimer.current !== null) {
            clearTimeout(pollTimer.current);
        }
    }, []);

    const read = React.useCallback(() => {
        api.list().then((rows) => {
            setList(rows);
            setFailed(false);
            bumpPluginList();
        }, () => setFailed(true));
    }, [api]);
    React.useEffect(read, [read]);
    // Only a changed list (a re-read, e.g. after a removal) drops an id it
    // lacks: a list older than the sidebar's must not undo a fresh choice (the
    // detail reads by id, so it opens anyway).
    const selectedRef = React.useRef(selected);
    selectedRef.current = selected;
    React.useEffect(() => {
        const current = selectedRef.current;
        if (list && current !== null
            && !list.some((item) => item.id === current)) {
            setPluginSelection(null);
        }
    }, [list]);
    // The detail comes after the list, install and catalog: bring it into
    // view when a plugin gets opened (from the sidebar, or on mounting).
    const detailRef = React.useRef<HTMLDivElement | null>(null);
    React.useEffect(() => {
        if (shell && selected) {
            detailRef.current?.scrollIntoView?.({block: "start"});
        }
    }, [shell, selected]);

    const onError = React.useCallback((text: string) => {
        showSnackbar(text, "error");
    }, []);

    const checkUpdates = React.useCallback((force: boolean) => {
        if (pollTimer.current !== null) {
            clearTimeout(pollTimer.current);
            pollTimer.current = null;
        }
        const generation = ++checkGeneration.current;
        const current = () => alive.current
            && generation === checkGeneration.current;
        setChecking(true);
        // The host answers after waiting up to 30 s; a check still running
        // then is asked again (never forced: the floor would refuse it).
        const ask = (askForce: boolean, polls: number) => {
            api.checkUpdates(askForce).then((next) => {
                if (!current()) {
                    return;
                }
                setUpdates(next);
                if (askForce && next.throttled) {
                    showSnackbar(i18n.t("plugins_updates_throttled"), "info");
                }
                if (next.checking && polls < UPDATE_CHECK_REPOLLS) {
                    pollTimer.current = setTimeout(() => {
                        pollTimer.current = null;
                        ask(false, polls + 1);
                    }, UPDATE_CHECK_REPOLL_MS);
                    return;
                }
                setChecking(false);
            }, () => {
                if (!current()) {
                    return;
                }
                if (askForce) {
                    onError(i18n.t("plugins_updates_check_failed"));
                }
                setChecking(false);
            });
        };
        ask(force, 0);
    }, [api, onError]);
    // Not outside the shared view: the route is SHELL.
    React.useEffect(() => {
        if (shell) {
            checkUpdates(false);
        }
        // Once per opening (and when the access settles as the shell).
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [shell]);

    const flow = useInstallFlow({
        api, language,
        onChanged: () => {
            read();
            setReloadKey((n) => n + 1);
            checkUpdates(false);
        },
        onError,
        onDone: (text) => showSnackbar(text, "success")});

    const updateOf = (id: string): string =>
        updates?.updates.find((u) => u.id === id)?.latest ?? "";

    return (
        <GuideFrame panel="plugins" title={i18n.t("plugins_title")}
                    description={i18n.t("plugins_description")}
                    openInBrowser={false}>
            {access === "failed" ? (
                <Alert severity="error" data-testid="plugin-access-failed"
                       action={
                           <Button color="inherit" size="small" onClick={retry}>
                               {i18n.t("plugins_retry")}
                           </Button>}>
                    {i18n.t("plugins_access_failed")}
                </Alert>
            ) : null}
            {failed ? (
                <Alert severity="error" action={
                    <Button color="inherit" size="small" onClick={read}>
                        {i18n.t("plugins_retry")}
                    </Button>}>
                    {i18n.t("plugins_list_failed")}
                </Alert>
            ) : null}
            <CardFrame title={i18n.t("plugins_list")}>
                {list && list.length === 0 ? (
                    <Note>{i18n.t("plugins_list_empty")}</Note>
                ) : null}
                <Stack spacing={1} data-testid="plugin-list">
                    {(list ?? []).map((item) => (
                        <Box key={item.id} component="button" type="button"
                             data-testid={`plugin-row-${item.id}`}
                             aria-pressed={selected === item.id}
                             disabled={!shell}
                             onClick={() => setSelected(item.id)}
                             sx={{
                                 display: "flex", alignItems: "center", gap: 1.5,
                                 p: 1, textAlign: "left", cursor: "pointer",
                                 font: "inherit", color: "inherit",
                                 bgcolor: selected === item.id
                                     ? "action.selected" : "transparent",
                                 border: 1, borderColor: "divider",
                                 borderRadius: 1,
                                 "&:disabled": {cursor: "default"},
                             }}>
                            <Avatar variant="rounded"
                                    src={item.has_icon
                                        ? api.iconUrl(item.id) : undefined}
                                    alt="">
                                {pluginText(item.name, language).slice(0, 1)}
                            </Avatar>
                            <Box sx={{flex: 1, minWidth: 0}}>
                                <Stack direction="row" spacing={1}
                                       alignItems="center">
                                    <Chip size="small" variant="outlined"
                                          label={i18n.t(
                                              `plugins_badge_${item.badge}`)}/>
                                    <Typography variant="subtitle2" noWrap>
                                        {pluginText(item.name, language)}
                                    </Typography>
                                </Stack>
                                <Typography variant="caption"
                                            color="text.secondary">
                                    {[item.author, versionLabel(item.version),
                                      sizeLabel(item.size_bytes)]
                                        .filter(Boolean).join(" · ")}
                                </Typography>
                            </Box>
                            {updateOf(item.id) ? (
                                <Chip size="small" color="info"
                                      data-testid={`plugin-update-chip-${item.id}`}
                                      label={i18n.t("plugins_update_chip", {
                                          version: versionLabel(
                                              updateOf(item.id))})}/>
                            ) : null}
                            <Chip size="small"
                                  label={i18n.t(`plugins_state_${item.state}`)}/>
                        </Box>
                    ))}
                </Stack>
                {shell ? (
                    <InstallSection flow={flow}/>
                ) : null}
                {shell ? (
                    <Stack direction="row" spacing={1} alignItems="center"
                           flexWrap="wrap" useFlexGap>
                        <Button size="small" variant="outlined"
                                disabled={checking}
                                data-testid="plugin-updates-check"
                                onClick={() => checkUpdates(true)}>
                            {i18n.t("plugins_updates_check")}
                        </Button>
                        {checking ? (
                            <CircularProgress
                                size={16} data-testid="plugin-updates-spinner"/>
                        ) : null}
                        {updates?.checked_at ? (
                            <Typography variant="caption"
                                        color="text.secondary"
                                        data-testid="plugin-updates-time">
                                {i18n.t("plugins_updates_checked", {
                                    time: startedText(
                                        updates.checked_at, language)})}
                            </Typography>
                        ) : null}
                        {updates && updates.failed.length > 0 ? (
                            <Typography variant="caption" color="warning.main"
                                        data-testid="plugin-updates-failed">
                                {i18n.t("plugins_updates_failed", {
                                    count: updates.failed.length})}
                            </Typography>
                        ) : null}
                    </Stack>
                ) : null}
                {access === "elsewhere" ? (
                    <Note>{i18n.t("plugins_browser_note")}</Note>
                ) : null}
            </CardFrame>
            {shell ? (
                <PluginBrowse api={api} language={language} flow={flow}
                              list={list}
                              onError={onError}/>
            ) : null}
            {shell ? flow.dialog : null}
            {shell && selected ? (
                <Box ref={detailRef}>
                    <PluginDetailView api={api} id={selected}
                                      language={language}
                                      flow={flow} reloadKey={reloadKey}
                                      onChanged={read} onError={onError}
                                      onRemoved={() => {
                                          setSelected(null);
                                          read();
                                      }}/>
                </Box>
            ) : null}
            {shell ? (
                <DevSection api={api} onChanged={read} onError={onError}/>
            ) : null}
        </GuideFrame>
    );
}

export default function PluginsPage({api = httpPluginsApi}: {
    api?: PluginsApi;
}) {
    return (
        <FeedbackProvider>
            <PluginsContent api={api}/>
        </FeedbackProvider>
    );
}
