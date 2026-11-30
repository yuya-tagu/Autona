import React from "react";
import {Alert, Box, Button, Chip, Stack, Typography} from "@mui/material";
import i18n from "../i18n/config";
import {CardFrame, Note} from "../GuidePages/parts";
import {PluginsApi} from "./pluginsApi";
import {Listing, ListingRow, PluginListItem} from "./pluginTypes";
import {pluginText, startedText, versionLabel} from "./pluginText";
import {InstallFlow} from "./InstallSection";

// "Find" (ADR-009 D7, P5b): the listed plugins, read from the host (which
// fetches the listing). A listed plugin installs through the same consent
// flow as a zip; templates and tools are a link only. The page never holds a
// URL: the GitHub link is asked for by the row's id.

export default function PluginBrowse({api, language, flow, list, onError}: {
    api: PluginsApi;
    language: string;
    flow: InstallFlow;
    // The page's installed list: when it changes (removed, enabled, ...) the
    // installed marks are read again.
    list: PluginListItem[] | null;
    onError: (text: string) => void;
}) {
    const [listing, setListing] = React.useState<Listing | null>(null);
    const [failed, setFailed] = React.useState(false);
    const [loading, setLoading] = React.useState(false);
    const live = React.useRef(true);
    React.useEffect(() => () => {
        live.current = false;
    }, []);

    const load = React.useCallback(() => {
        setLoading(true);
        api.listing(true).then((next) => {
            if (live.current) {
                setListing(next);
                setFailed(false);
            }
        }, () => {
            if (live.current) {
                setFailed(true);
            }
        }).finally(() => {
            if (live.current) {
                setLoading(false);
            }
        });
    }, [api]);
    // Opening the section reads the listing afresh.
    React.useEffect(load, [load]);

    // The installed mark follows an install that finished.
    const wasBusy = React.useRef(false);
    React.useEffect(() => {
        if (wasBusy.current && !flow.busy) {
            load();
        }
        wasBusy.current = flow.busy;
    }, [flow.busy, load]);

    // The installed marks follow the list's later changes. The host answers
    // them from the registry: no fetch (refresh=false), so the 60 s floor is
    // not touched.
    const lastList = React.useRef(list);
    React.useEffect(() => {
        const before = lastList.current;
        lastList.current = list;
        if (before === null || before === list) {
            return;
        }
        api.listing(false).then((next) => {
            if (live.current) {
                setListing(next);
            }
        }, () => {});
    }, [api, list]);

    const openRepo = (row: ListingRow) => {
        api.openListingLink(row.id).catch((error) => onError(
            (error as {code?: string} | null)?.code === "blocked"
                ? i18n.t("plugins_link_blocked")
                : i18n.t("plugins_link_failed")));
    };

    // Where the rows came from (the host's source) and whether the last
    // fetch failed.
    const status = () => {
        if (!listing) {
            return null;
        }
        const time = listing.fetched_at
            ? startedText(listing.fetched_at, language) : "";
        switch (listing.source) {
        case "network":
            return listing.failed
                ? i18n.t("plugins_browse_stale_network", {time})
                : time ? i18n.t("plugins_browse_fetched", {time}) : null;
        case "copy":
            return listing.failed
                ? i18n.t("plugins_browse_stale")
                : i18n.t("plugins_browse_copy", {time});
        case "bundled":
            return listing.failed
                ? i18n.t("plugins_browse_stale_bundled")
                : i18n.t("plugins_browse_bundled");
        default:
            return i18n.t("plugins_browse_none");
        }
    };

    return (
        <CardFrame title={i18n.t("plugins_browse")}>
            <Alert severity="warning" data-testid="plugin-browse-warning">
                {i18n.t("plugins_browse_warning")}
            </Alert>
            <Stack direction="row" spacing={1} alignItems="center">
                <Button size="small" variant="outlined" disabled={loading}
                        data-testid="plugin-browse-reload" onClick={load}>
                    {i18n.t("plugins_browse_reload")}
                </Button>
                <Typography variant="caption" color="text.secondary"
                            data-testid="plugin-browse-status">
                    {loading ? i18n.t("plugins_browse_loading") : status()}
                </Typography>
            </Stack>
            {failed ? (
                <Alert severity="error" data-testid="plugin-browse-failed">
                    {i18n.t("plugins_browse_failed")}
                </Alert>
            ) : null}
            {listing && listing.rows.length === 0 ? (
                <Note>{i18n.t("plugins_browse_empty")}</Note>
            ) : null}
            <Stack spacing={1} data-testid="plugin-browse-list">
                {(listing?.rows ?? []).map((row) => {
                    const blocked = row.blocked !== null;
                    return (
                        <Box key={`${row.kind}:${row.id}`}
                             data-testid={`plugin-browse-row-${row.id}`}
                             sx={{display: "flex", alignItems: "center",
                                  gap: 1.5, p: 1, border: 1,
                                  borderColor: "divider", borderRadius: 1}}>
                            <Box sx={{flex: 1, minWidth: 0}}>
                                <Stack direction="row" spacing={1}
                                       alignItems="center">
                                    {row.kind !== "plugin" ? (
                                        <Chip size="small" variant="outlined"
                                              data-testid="plugin-browse-kind"
                                              label={i18n.t(
                                                  `plugins_browse_kind_${row.kind}`)}/>
                                    ) : null}
                                    <Typography variant="subtitle2">
                                        {pluginText(row.summary, language)}
                                    </Typography>
                                </Stack>
                                <Typography variant="caption"
                                            color="text.secondary">
                                    {[row.id, row.author, row.listed_at]
                                        .filter(Boolean).join(" · ")}
                                </Typography>
                                {blocked ? (
                                    <Typography variant="body2" color="error"
                                                data-testid="plugin-browse-blocked">
                                        {pluginText(row.blocked, language)}
                                    </Typography>
                                ) : null}
                            </Box>
                            {/* A blocked row opens nothing (the host refuses
                                it too). */}
                            {!blocked ? (
                                <Button size="small"
                                        data-testid={`plugin-browse-link-${row.id}`}
                                        onClick={() => openRepo(row)}>
                                    {i18n.t("plugins_browse_github")}
                                </Button>
                            ) : null}
                            {row.kind === "plugin" && !blocked ? (
                                <Button size="small" variant="contained"
                                        data-testid={`plugin-browse-install-${row.id}`}
                                        disabled={row.installed || flow.busy}
                                        onClick={() => flow.startListing(
                                            row.id)}>
                                    {row.installed
                                        ? i18n.t("plugins_browse_installed", {
                                            version: versionLabel(row.version)})
                                        : i18n.t("plugins_browse_install")}
                                </Button>
                            ) : null}
                        </Box>
                    );
                })}
            </Stack>
        </CardFrame>
    );
}
