import React from "react";
import {Box, List, ListItemButton, ListSubheader} from "@mui/material";
import i18n from "../i18n/config";
import {DARK_TOKENS as tokens} from "../themes";
import {NAV_SECTIONS, iconUrl} from "./navTable";
import {ROW_HEIGHT} from "./parts";
import {usePanelShell} from "../PanelShell/context";
import {httpPluginsApi} from "../PluginsPage/pluginsApi";
import {PluginListItem} from "../PluginsPage/pluginTypes";
import {pluginText} from "../PluginsPage/pluginText";
import {
    setPluginSelection,
    usePluginSelection,
} from "../PluginsPage/pluginSelection";

// The AppShell's navigation (ADR-005 S-final SF-5a-3): the Qt sidebar's
// items under their headings, the page shown highlighted (crimson tint,
// brand text). A menu page (Settings, the guides, About, the game assets
// page) is none of them: nothing is highlighted then. An item moves the
// router (hostApi's navigateToPanel: no reload, the URL's query kept).
// Every item always shows: the archive clipper's too, whose page installs
// its worker (ADR-006 A7; until then it showed only while the worker was
// there).
// The heading the installed plugins are listed under (after its fixed items).
const PLUGINS_HEADING = "app_plugins_category";

function NavButton({current, icon, label, onClick}: {
    current: boolean;
    icon: string;
    label: string;
    onClick: () => void;
}) {
    return (
        <ListItemButton
            selected={current}
            aria-current={current ? "page" : undefined}
            onClick={onClick}
            sx={{
                minHeight: ROW_HEIGHT,
                px: 1,
                py: 0,
                mb: "1px",
                gap: 1,
                borderRadius: "6px",
                color: tokens.textSecondary,
                fontSize: "0.8125rem",
                "&:hover": {
                    bgcolor: "rgba(255, 255, 255, 0.06)",
                },
                "&.Mui-selected, &.Mui-selected:hover": {
                    bgcolor: "rgba(220, 20, 60, 0.18)",
                    color: tokens.brand,
                    fontWeight: 600,
                },
            }}
        >
            <Box component="img" src={icon} alt=""
                 sx={{width: 16, height: 16, flexShrink: 0}}/>
            <Box component="span"
                 sx={{minWidth: 0, overflow: "hidden",
                      textOverflow: "ellipsis", whiteSpace: "nowrap"}}>
                {label}
            </Box>
        </ListItemButton>
    );
}

// `plugins`: the installed plugins (built-in left out), listed after the
// fixed items of the plugins heading; an item opens the plugins page on that
// plugin (pluginSelection.ts). On the plugins page the open plugin's item is
// the highlighted one, the fixed "Plugins" item when none is open.
export function Nav({panel, go, plugins}: {
    panel: string;
    go: (panel: string) => void;
    plugins: PluginListItem[];
}) {
    const {language} = usePanelShell();
    const selection = usePluginSelection();
    const activePlugin = plugins.some((row) => row.id === selection)
        ? selection : null;
    return (
        <Box component="nav" aria-label={i18n.t("app_navigation")}
             sx={{flex: 1, minHeight: 0, overflowY: "auto", px: 1,
                  pt: 0, pb: "10px"}}>
            {NAV_SECTIONS.map((section) => {
                const headingId = `app-nav-${section.heading}`;
                return (
                    <List key={section.heading} dense disablePadding
                          aria-labelledby={headingId}
                          subheader={(
                              <ListSubheader
                                  id={headingId}
                                  disableSticky
                                  disableGutters
                                  sx={{bgcolor: "transparent",
                                       color: tokens.textMuted,
                                       fontSize: "0.6875rem",
                                       fontWeight: 700,
                                       lineHeight: 1.4,
                                       mt: "10px",
                                       mb: "3px"}}>
                                  {i18n.t(section.heading)}
                              </ListSubheader>
                          )}>
                        {section.items.map((item) => {
                            const isPlugins = item.panel === "plugins";
                            const current = item.panel === panel
                                && (!isPlugins || activePlugin === null);
                            return (
                                <NavButton
                                    key={item.panel}
                                    current={current}
                                    icon={iconUrl(item.icon)}
                                    label={i18n.t(item.label)}
                                    onClick={() => {
                                        if (isPlugins) {
                                            setPluginSelection(null);
                                        }
                                        go(item.panel);
                                    }}/>
                            );
                        })}
                        {section.heading === PLUGINS_HEADING
                            && plugins.map((row) => (
                                <NavButton
                                    key={`plugin:${row.id}`}
                                    current={panel === "plugins"
                                        && activePlugin === row.id}
                                    icon={row.has_icon
                                        ? httpPluginsApi.iconUrl(row.id)
                                        : iconUrl("list.svg")}
                                    label={pluginText(row.name, language)}
                                    onClick={() => {
                                        setPluginSelection(row.id);
                                        go("plugins");
                                    }}/>
                            ))}
                    </List>
                );
            })}
        </Box>
    );
}
