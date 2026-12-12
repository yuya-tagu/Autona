import React from "react";
import {
    Alert,
    Button,
    Card,
    CardContent,
    Stack,
    TextField,
    Tooltip,
    Typography,
} from "@mui/material";
import i18n from "../i18n/config";
import {showSnackbar} from "../ScoreboardPage/Feedback";
import {copyText} from "../PanelShell/clipboard";
import {BattleFormat} from "../PanelShell/useBattleFormat";
import {overlayObsUrl} from "../CommentaryPage/DesignPane";
import {LayoutEntry} from "../CommentaryPage/SideCards";

// The Board page's cards beside the colours (ADR-005 S4s): opening the Designer
// and how to add the scoreboard to OBS (the winner popup is the Effects
// page's). OBS gets the http URL: as a local file the page polls
// out/program_state.json every 64 ms, and OBS holding it open made the app's
// atomic replace fail (updates stopped reaching OBS).

// Exactly what the desktop's view keeps to itself and opens its Designer window
// for, rather than handing it to the default browser
// (_IsDesignerUrl in src/AutonaWebPanelHost.py). In a browser it is the
// Designer's page, which says to open it from the desktop app.
const DESIGNER_URL = "/web?view=designer";

export function DesignerCard() {
    const title = i18n.t("board_designer_title");
    return (
        <Card variant="outlined" component="section" aria-label={title}>
            <CardContent>
                <Stack spacing={1}>
                    <Typography variant="subtitle1" component="h2">
                        {title}
                    </Typography>
                    <Typography variant="body2" color="text.secondary">
                        {i18n.t("board_designer_description")}
                    </Typography>
                    <Tooltip title={i18n.t("board_designer_tooltip")}
                             describeChild>
                        <Button
                            variant="outlined"
                            size="small"
                            onClick={() => window.open(
                                DESIGNER_URL, "_blank", "noopener")}
                        >
                            {i18n.t("board_designer_open")}
                        </Button>
                    </Tooltip>
                </Stack>
            </CardContent>
        </Card>
    );
}

// An address to put in OBS's "URL" field, with its copy. Selects itself on
// focus.
export function UrlRow({label, url}: {label: string; url: string | null}) {
    const copy = async () => {
        if (url && await copyText(url)) {
            showSnackbar(i18n.t("commentary_obs_copied"), "success");
        } else {
            showSnackbar(i18n.t("commentary_obs_copy_failed"), "error");
        }
    };
    return (
        <Stack spacing={1}>
            <TextField
                size="small"
                value={url ?? ""}
                slotProps={{htmlInput: {readOnly: true, "aria-label": label}}}
                onFocus={(event) => event.target.select()}
                fullWidth
            />
            <Stack direction="row" spacing={1}>
                <Button
                    variant="contained"
                    size="small"
                    disabled={!url}
                    onClick={copy}
                    aria-label={`${label}: ${i18n.t("commentary_obs_copy")}`}
                >
                    {i18n.t("commentary_obs_copy")}
                </Button>
            </Stack>
        </Stack>
    );
}

export function ObsFilesCard({design, format}: {
    // The design shown: its URL is what OBS gets (null: none installed).
    design: LayoutEntry | null;
    // The battle format in force (null: not read): team and crew are other
    // boards, so their URL carries ?scoreboardNumber= and the card says so.
    format: BattleFormat | null;
}) {
    const title = i18n.t("board_obs_title");
    const board = format && format.board > 1 ? format.board : undefined;
    return (
        <Card variant="outlined" component="section" aria-label={title}>
            <CardContent>
                <Stack spacing={1}>
                    <Typography variant="subtitle1" component="h2">
                        {title}
                    </Typography>
                    {[1, 2, 3].map((step) => (
                        <Typography key={step} variant="body2">
                            {`${step}. ${i18n.t(`board_obs_step_${step}`)}`}
                        </Typography>
                    ))}
                    <UrlRow
                        label={i18n.t("board_obs_design_url")}
                        url={design ? overlayObsUrl(design, board) : null}
                    />
                    {format && board && (
                        <Alert severity="info">
                            {i18n.t(format.format === "crew"
                                ? "board_obs_format_crew"
                                : "board_obs_format_team")}
                        </Alert>
                    )}
                </Stack>
            </CardContent>
        </Card>
    );
}
