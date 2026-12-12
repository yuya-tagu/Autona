import React from "react";
import {Alert, Box, Card, CardContent, Stack, Typography} from "@mui/material";
import i18n from "../i18n/config";
import {BACKEND_PORT} from "../env";
import {FeedbackProvider} from "../ScoreboardPage/Feedback";
import {usePanelShell} from "../PanelShell/context";
import {useBattleFormat} from "../PanelShell/useBattleFormat";
import {OBS_HOST} from "../CommentaryPage/SideCards";
import {UrlRow} from "../BoardPage/Cards";

// The Effects panel as a React page, /web/effects: the on-stream effects that
// are not the scoreboard itself. Today that is the winner popup (WINNER /
// CHAMPION): how to add it to OBS by its http URL (never as a local file: OBS
// holding out/program_state.json open stopped the updates reaching it), which
// follows the battle format (team and crew are other boards, so the URL
// carries ?scoreboardNumber=).

const WINNER_POPUP_PATH = "/layout/winner_popup/index.html";

function EffectsContent() {
    const {language} = usePanelShell();
    const format = useBattleFormat();

    React.useEffect(() => {
        const previous = document.title;
        document.title = `Autona ${i18n.t("effects_title")}`;
        return () => {
            document.title = previous;
        };
    }, [language]);

    const board = format && format.board > 1 ? format.board : undefined;
    const url = `http://${OBS_HOST}:${BACKEND_PORT}${WINNER_POPUP_PATH}${
        board ? `?scoreboardNumber=${board}` : ""}`;
    const popupTitle = i18n.t("effects_popup_title");

    return (
        <Box component="main" sx={{p: 2, maxWidth: 720}}>
            <Stack spacing={2}>
                <Typography variant="h6" component="h1">
                    {i18n.t("effects_title")}
                </Typography>
                <Card variant="outlined" component="section"
                      aria-label={popupTitle}>
                    <CardContent>
                        <Stack spacing={1}>
                            <Typography variant="subtitle1" component="h2">
                                {popupTitle}
                            </Typography>
                            <Typography variant="body2" color="text.secondary">
                                {i18n.t("effects_popup_hint")}
                            </Typography>
                            {[1, 2, 3].map((step) => (
                                <Typography key={step} variant="body2">
                                    {`${step}. ${i18n.t(`effects_step_${step}`)}`}
                                </Typography>
                            ))}
                            <UrlRow label={i18n.t("effects_popup_url")} url={url}/>
                            {format && board && (
                                <Alert severity="info">
                                    {i18n.t(format.format === "crew"
                                        ? "effects_format_crew"
                                        : "effects_format_team")}
                                </Alert>
                            )}
                        </Stack>
                    </CardContent>
                </Card>
            </Stack>
        </Box>
    );
}

export default function EffectsPage() {
    return (
        <FeedbackProvider>
            <EffectsContent/>
        </FeedbackProvider>
    );
}
