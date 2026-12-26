"""Route/event ledger snapshot for AutonaWebServer.

Step 3e of the startup redesign moved the Flask app, the SocketIO server and
all ~90 route/event handlers out of the ``WebServer`` class body (where they
ran as an import side effect) into the module-level ``_build_web_app()``
factory, which ``WebServer.__init__`` calls once. Nothing about the exposed
surface may change in that move -- OBS browser sources, the React Web UI and
the external control API all address these URLs and event names verbatim.

The ledger below was dumped from the pre-refactor code and is pinned here, so
a dropped, duplicated or renamed handler fails loudly instead of silently
returning 404 to a stream overlay. Update it only together with a deliberate,
documented API change (external routes: ADR-001 / ADR-003).

Like tests/test_import_side_effects.py this runs in a subprocess, so the
module is observed in a fresh interpreter that no other test has imported it
in. The seeded temp cwd is needed for the same reason as there -- several
modules in the import chain read data files relative to Path.cwd().
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = PROJECT_ROOT / "src"

# (rule, endpoint, comma-joined sorted methods)
#
# ADR-005 S3a changed two rows on purpose: the Flask static folder (which
# served the whole working directory under /./) is gone, and file_request no
# longer takes POST (nothing posted to a file; see the route's comment).
# ADR-005 S4a added /web/<panel> on web_index (the React panels' pages), and
# S-final SF-5a-3 /web/app/<panel> (the same pages in the AppShell).
EXPECTED_ROUTES = [
    ('/', 'web_index', 'GET,HEAD,OPTIONS'),
    ('/<path:filename>', 'file_request', 'GET,HEAD,OPTIONS'),
    # ADR-007 D4: an off-screen render's held images (the preview listener's).
    ('/render-asset/<asset_id>', 'render_asset', 'GET,HEAD,OPTIONS'),
    ('/api/designer/projects', 'designer_list_projects', 'GET,HEAD,OPTIONS'),
    ('/api/designer/projects', 'designer_save_project', 'OPTIONS,POST'),
    ('/api/designer/projects/<slug>', 'designer_delete_project', 'DELETE,OPTIONS'),
    ('/api/designer/projects/<slug>', 'designer_load_project', 'GET,HEAD,OPTIONS'),
    ('/api/designer/imports', 'designer_receive_import', 'OPTIONS,POST'),
    ('/api/designer/imports/<import_id>', 'designer_get_import', 'GET,HEAD,OPTIONS'),
    ('/api/designer/imports/latest', 'designer_latest_import', 'GET,HEAD,OPTIONS'),
    ('/api/designer/pairing', 'designer_pairing_code', 'GET,HEAD,OPTIONS'),
    ('/api/designer/pairing/regenerate', 'designer_regenerate_pairing_code', 'OPTIONS,POST'),
    ('/characters', 'get_characters', 'GET,HEAD,OPTIONS'),
    ('/current-game', 'get_current_game', 'GET,HEAD,OPTIONS'),
    ('/display-option', 'post_display_option', 'OPTIONS,POST'),
    ('/games', 'get_games', 'GET,HEAD,OPTIONS'),
    ('/get-comms', 'get_comms', 'GET,HEAD,OPTIONS'),
    ('/get-match-<setId>', 'get_match', 'GET,HEAD,OPTIONS'),
    ('/get-sets', 'get_sets', 'GET,HEAD,OPTIONS'),
    ('/load-commentator-from-tag-<caster>', 'load_commentator_from_tag', 'GET,HEAD,OPTIONS'),
    ('/match-names', 'get_match_names', 'GET,HEAD,OPTIONS'),
    ('/playerdb', 'playerdb', 'GET,HEAD,OPTIONS'),
    ('/program-state', 'program_state', 'GET,HEAD,OPTIONS'),
    ('/score', 'post_score', 'OPTIONS,POST'),
    ('/scoreboard', 'web_index', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-clear-all', 'clear_all', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-crew-active<team>-<member>', 'crew_set_active', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-crew-member<team>-<member>-stockdown', 'crew_member_stockdown', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-crew-member<team>-<member>-stockup', 'crew_member_stockup', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-get', 'get_route', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-get-set', 'get_set', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-get-swap', 'get_swap', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-get-thumbnail-<fileFormat>', 'get_thumbnail', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-load-player-from-tag-<team>-<player>', 'load_player_from_tag', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-load-set', 'load_set', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-open-set', 'open_sets', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-pull-stream', 'pull_stream_set', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-reset-match', 'reset_match', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-reset-players', 'reset_players', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-reset-scores', 'reset_scores', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-set', 'set_route', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-stats-history-sets-<player>', 'stats_history_sets', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-stats-last-sets-<player>', 'stats_last_sets', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-stats-recent-sets', 'stats_recent_sets', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-stats-upset-factor', 'stats_upset_factor', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-swap-teams', 'swap_teams', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-team<team>-color-<color>', 'team_color', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-team<team>-scoredown', 'team_scoredown', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-team<team>-scoreup', 'team_scoreup', 'GET,HEAD,OPTIONS'),
    ('/scoreboard<scoreboardNumber>-update-team-<team>-<player>', 'set_team_data', 'OPTIONS,POST'),
    ('/set-tournament', 'set_tournament', 'GET,HEAD,OPTIONS'),
    ('/states', 'get_states', 'GET,HEAD,OPTIONS'),
    ('/team', 'web_index', 'GET,HEAD,OPTIONS'),
    ('/update-bracket', 'update_bracket', 'GET,HEAD,OPTIONS'),
    ('/update-commentary-<caster>', 'set_commentary_data', 'OPTIONS,POST'),
    ('/update-game', 'set_game', 'OPTIONS,POST'),
    ('/variants', 'get_variants', 'GET,HEAD,OPTIONS'),
    ('/web', 'web_index', 'GET,HEAD,OPTIONS'),
    # ADR-005 S4a: the React panels' pages (WebAccess.WEB_PANELS only).
    ('/web/<panel>', 'web_index', 'GET,HEAD,OPTIONS'),
    # ADR-005 S-final SF-5a-3: the same pages in the Web UI's AppShell.
    ('/web/app/<panel>', 'web_index', 'GET,HEAD,OPTIONS'),
]

# The /api/v1 blueprint (src/AutonaApiV1.py, ADR-001). WebServer.__init__
# registers it, not _build_web_app() -- hence "blueprints": [] below -- so it
# is pinned separately by test_api_v1_route_ledger. Same rule: update only
# with a documented API change (docs/architecture/external-control-api.md).
# score:set / players/<p> / display-options / countries/<code>/states were
# added for the Web UI's move off the legacy routes (ADR-001 Addendum
# 2026-10-21); commentary/* / layouts/selected/<kind> / colors/<feature> for
# the Commentary page (ADR-005 S4b); stream/* for the Stream page (S4e);
# GET / DELETE tournament, tournament/info, tournament/media* and
# colors/tournament for the Event page (S4g); countries and top8/* for the
# Top 8 page (S4i); analysis* for the Statistics page's match list (S4k);
# stats/overlays* for the Stats Display Settings page (S4l); players* and
# players/<p>:load for the player list (S4m); api-catalog and connection for
# the guides (ADR-005 S-final SF-3a); assets* for the asset packs (SF-3b);
# access-token* for the API guide's token, the shared view's alone (SF-4a-1);
# the asset jobs, the ZIP upload and the games folder's reveal, the shared
# view's alone too (SF-4b-1); shell-session for the shell request's ticket,
# the shared view's alone as well (SF-5a-1); archive* for the archive
# clipper's page, its reads this PC's alone, its writes the shared view's
# (ADR-006 A1), and the job's video and a set's frame, this PC's (A3),
# and the review's read, this PC's, its save and the export, the shared
# view's (A4), and the match log's days, this PC's, and the results'
# preparation, the shared view's (A5), and the title templates' reads and a
# set's thumbnail, this PC's, the templates' writes, the titles' preview and
# the thumbnails' drawing, the shared view's (A6), and the worker's install,
# its read this PC's, the install and its cancel the shared view's (A7), and
# the skins a set's characters may be drawn in, this PC's (A6).
EXPECTED_API_V1_ROUTES = [
    # The access token: the shared view's own fetches only (ADR-005 S-final
    # SF-4a-1, WebAccess.SHELL).
    ('/api/v1/access-token', 'api_v1.get_access_token', 'GET,HEAD,OPTIONS'),
    ('/api/v1/access-token:regenerate', 'api_v1.access_token_regenerate', 'OPTIONS,POST'),
    ('/api/v1/analysis', 'api_v1.get_analysis', 'GET,HEAD,OPTIONS'),
    ('/api/v1/analysis:refresh', 'api_v1.analysis_refresh', 'OPTIONS,POST'),
    # The API guide's catalogue (ADR-005 S-final SF-3a).
    ('/api/v1/api-catalog', 'api_v1.get_api_catalog', 'GET,HEAD,OPTIONS'),
    # The archive clipper (ADR-006 A1): the worker's status, the work
    # folder, the jobs (the reads WebAccess.THIS_PC, the writes
    # WebAccess.SHELL).
    # A game's skins and their icons (ADR-006 A6: a set's colours), THIS_PC
    # as the archive's other reads.
    ('/api/v1/archive/characters', 'api_v1.get_archive_characters', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/jobs', 'api_v1.get_archive_jobs', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/jobs', 'api_v1.archive_job_create', 'OPTIONS,POST'),
    ('/api/v1/archive/jobs/<job_id>', 'api_v1.get_archive_job', 'GET,HEAD,OPTIONS'),
    # The preview's files (ADR-006 A3): the job's video and a set's frame,
    # THIS_PC as the job.
    ('/api/v1/archive/jobs/<job_id>/frames/<no>', 'api_v1.get_archive_frame', 'GET,HEAD,OPTIONS'),
    # The review and the export (ADR-006 A4): the review's read THIS_PC as
    # the job, its save and the export SHELL.
    ('/api/v1/archive/jobs/<job_id>/review', 'api_v1.get_archive_review', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/jobs/<job_id>/review', 'api_v1.archive_review_update', 'OPTIONS,PUT'),
    # The stream's YouTube chapters from the confirmed sets: THIS_PC (names players).
    ('/api/v1/archive/jobs/<job_id>/chapters', 'api_v1.get_archive_chapters', 'GET,HEAD,OPTIONS'),
    # The thumbnails and the titles' preview (ADR-006 A6): a set's
    # thumbnail THIS_PC as the job, the drawing and the preview (it starts
    # the worker) SHELL.
    ('/api/v1/archive/jobs/<job_id>/thumbs/<no>', 'api_v1.get_archive_thumb', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/jobs/<job_id>/thumbs:generate', 'api_v1.archive_thumbs_generate', 'OPTIONS,POST'),
    ('/api/v1/archive/jobs/<job_id>/titles:preview', 'api_v1.archive_titles_preview', 'OPTIONS,POST'),
    ('/api/v1/archive/jobs/<job_id>/video', 'api_v1.get_archive_video', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/jobs/<job_id>/preview', 'api_v1.get_archive_preview', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/jobs/<job_id>:cancel', 'api_v1.archive_job_cancel', 'OPTIONS,POST'),
    ('/api/v1/archive/jobs/<job_id>:export', 'api_v1.archive_job_export', 'OPTIONS,POST'),
    ('/api/v1/archive/jobs/<job_id>:reanalyze', 'api_v1.archive_job_reanalyze', 'OPTIONS,POST'),
    ('/api/v1/archive/jobs/<job_id>:resume', 'api_v1.archive_job_resume', 'OPTIONS,POST'),
    ('/api/v1/archive/match-logs', 'api_v1.get_archive_match_logs', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/results:prepare', 'api_v1.archive_results_prepare', 'OPTIONS,POST'),
    ('/api/v1/archive/settings', 'api_v1.archive_settings_update', 'OPTIONS,PATCH'),
    ('/api/v1/archive/status', 'api_v1.get_archive_status', 'GET,HEAD,OPTIONS'),
    # The title templates (ADR-006 A6): the reads THIS_PC, the writes SHELL.
    ('/api/v1/archive/templates', 'api_v1.get_archive_templates', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/templates/<template_id>', 'api_v1.get_archive_template', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/templates/<template_id>', 'api_v1.archive_template_update', 'OPTIONS,PUT'),
    ('/api/v1/archive/templates/<template_id>', 'api_v1.archive_template_delete', 'DELETE,OPTIONS'),
    ('/api/v1/archive/templates/<template_id>:duplicate', 'api_v1.archive_template_duplicate', 'OPTIONS,POST'),
    # The worker's install (ADR-006 A7): the read THIS_PC, the install and
    # its cancel SHELL.
    ('/api/v1/archive/worker', 'api_v1.get_archive_worker', 'GET,HEAD,OPTIONS'),
    ('/api/v1/archive/worker:cancel', 'api_v1.archive_worker_cancel', 'OPTIONS,POST'),
    ('/api/v1/archive/worker:install', 'api_v1.archive_worker_install', 'OPTIONS,POST'),
    # The game asset packs: the list and the last job's state (ADR-005
    # S-final SF-3b), the jobs, the ZIP upload and the games folder's
    # reveal (SF-4b-1; all but the list WebAccess.SHELL), the picked
    # folder's import (SF-5a-2, SHELL).
    ('/api/v1/assets/games-folder:reveal', 'api_v1.reveal_games_folder', 'OPTIONS,POST'),
    ('/api/v1/assets/job', 'api_v1.get_assets_job', 'GET,HEAD,OPTIONS'),
    ('/api/v1/assets/job:cancel', 'api_v1.cancel_assets_job', 'OPTIONS,POST'),
    ('/api/v1/assets/packs', 'api_v1.get_asset_packs', 'GET,HEAD,OPTIONS'),
    ('/api/v1/assets/packs:install', 'api_v1.install_asset_packs', 'OPTIONS,POST'),
    ('/api/v1/assets/uploads', 'api_v1.upload_assets_zip', 'OPTIONS,POST'),
    ('/api/v1/assets/uploads/<upload_id>', 'api_v1.drop_asset_upload', 'DELETE,OPTIONS'),
    ('/api/v1/assets:importFolder', 'api_v1.import_assets_folder', 'OPTIONS,POST'),
    ('/api/v1/assets:importZip', 'api_v1.import_assets_zip', 'OPTIONS,POST'),
    ('/api/v1/battle-format', 'api_v1.get_battle_format', 'GET,HEAD,OPTIONS'),
    ('/api/v1/battle-format', 'api_v1.battle_format_set', 'OPTIONS,PUT'),
    ('/api/v1/bracket:refresh', 'api_v1.bracket_refresh', 'OPTIONS,POST'),
    ('/api/v1/characters', 'api_v1.get_characters', 'GET,HEAD,OPTIONS'),
    ('/api/v1/colors/<feature>', 'api_v1.colors_update', 'OPTIONS,PATCH'),
    ('/api/v1/colors/tournament', 'api_v1.colors_tournament_update', 'OPTIONS,PATCH'),
    ('/api/v1/commentary', 'api_v1.get_commentary', 'GET,HEAD,OPTIONS'),
    ('/api/v1/commentary/<int:slot>', 'api_v1.commentary_update', 'OPTIONS,PATCH'),
    ('/api/v1/commentary/<int:slot>/player', 'api_v1.commentary_player', 'OPTIONS,POST'),
    ('/api/v1/commentary/options', 'api_v1.get_commentary_options', 'GET,HEAD,OPTIONS'),
    ('/api/v1/commentary/reorder', 'api_v1.commentary_reorder', 'OPTIONS,POST'),
    ('/api/v1/commentary/roster', 'api_v1.get_commentary_roster', 'GET,HEAD,OPTIONS'),
    ('/api/v1/commentary/roster', 'api_v1.commentary_roster_save', 'OPTIONS,PUT'),
    ('/api/v1/commentary/roster:delete', 'api_v1.commentary_roster_delete', 'OPTIONS,POST'),
    # What the guides show of the server and its files (SF-3a).
    ('/api/v1/connection', 'api_v1.get_connection', 'GET,HEAD,OPTIONS'),
    ('/api/v1/countries', 'api_v1.get_countries', 'GET,HEAD,OPTIONS'),
    ('/api/v1/countries/<code>/states', 'api_v1.get_country_states', 'GET,HEAD,OPTIONS'),
    ('/api/v1/display-options', 'api_v1.display_options_update', 'OPTIONS,PATCH'),
    ('/api/v1/game', 'api_v1.game_set', 'OPTIONS,POST'),
    ('/api/v1/games', 'api_v1.get_games', 'GET,HEAD,OPTIONS'),
    ('/api/v1/games/current', 'api_v1.get_current_game', 'GET,HEAD,OPTIONS'),
    ('/api/v1/health', 'api_v1.health', 'GET,HEAD,OPTIONS'),
    ('/api/v1/layouts', 'api_v1.get_layouts', 'GET,HEAD,OPTIONS'),
    # The layout kit (ADR-008 L2): its AI text (SHELL).
    ('/api/v1/layouts/kit/<kind>/ai-prompt', 'api_v1.get_layout_ai_prompt', 'GET,HEAD,OPTIONS'),
    ('/api/v1/layouts/selected/<kind>', 'api_v1.get_selected_layout', 'GET,HEAD,OPTIONS'),
    ('/api/v1/layouts/selected/<kind>', 'api_v1.select_layout', 'OPTIONS,PUT'),
    ('/api/v1/layouts/selected/board/obs-path', 'api_v1.get_board_files', 'GET,HEAD,OPTIONS'),
    ('/api/v1/layouts/selected/board:reveal', 'api_v1.reveal_board_file', 'OPTIONS,POST'),
    # The layout kit (ADR-008 L2): make a design, open its folder (SHELL).
    ('/api/v1/layouts:create', 'api_v1.create_layout', 'OPTIONS,POST'),
    ('/api/v1/layouts:reveal', 'api_v1.reveal_layout_folder', 'OPTIONS,POST'),
    ('/api/v1/layouts/folder:reveal', 'api_v1.reveal_layouts_folder', 'OPTIONS,POST'),
    ('/api/v1/match-names', 'api_v1.get_match_names', 'GET,HEAD,OPTIONS'),
    ('/api/v1/match-names/candidates', 'api_v1.get_match_name_candidates', 'GET,HEAD,OPTIONS'),
    ('/api/v1/players', 'api_v1.get_players', 'GET,HEAD,OPTIONS'),
    ('/api/v1/players', 'api_v1.player_save', 'OPTIONS,PUT'),
    ('/api/v1/players/entrants', 'api_v1.get_player_entrants', 'GET,HEAD,OPTIONS'),
    ('/api/v1/players:delete', 'api_v1.player_delete', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>', 'api_v1.get_scoreboard', 'GET,HEAD,OPTIONS'),
    ('/api/v1/scoreboards/<int:n>/follow', 'api_v1.get_scoreboard_follow', 'GET,HEAD,OPTIONS'),
    ('/api/v1/scoreboards/<int:n>/match', 'api_v1.match_update', 'OPTIONS,PATCH'),
    ('/api/v1/scoreboards/<int:n>/pending', 'api_v1.get_scoreboard_pending', 'GET,HEAD,OPTIONS'),
    ('/api/v1/scoreboards/<int:n>/post', 'api_v1.get_scoreboard_post', 'GET,HEAD,OPTIONS'),
    ('/api/v1/scoreboards/<int:n>/score:reset', 'api_v1.score_reset', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>/score:set', 'api_v1.score_set', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>/set', 'api_v1.set_update', 'OPTIONS,PATCH'),
    ('/api/v1/scoreboards/<int:n>/stats:refresh', 'api_v1.stats_refresh', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/color', 'api_v1.team_color', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/members/<int:m>', 'api_v1.crew_member_update', 'OPTIONS,PATCH'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/members/<int:m>/stock:adjust', 'api_v1.crew_member_stock_adjust', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/players/<int:p>', 'api_v1.player_update', 'OPTIONS,PATCH'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/players/<int:p>/characters/<int:row>', 'api_v1.player_character_update', 'OPTIONS,PATCH'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/players/<int:p>/fields', 'api_v1.player_fields_update', 'OPTIONS,PATCH'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/players/<int:p>:clear', 'api_v1.player_clear', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/players/<int:p>:load', 'api_v1.player_load', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/players:swap', 'api_v1.player_swap', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>/teams/<int:t>/score:adjust', 'api_v1.score_adjust', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:apply', 'api_v1.apply_changes', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:clear', 'api_v1.clear', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:discard', 'api_v1.discard_changes', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:follow', 'api_v1.follow', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:load-set', 'api_v1.load_set', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:pull-stream', 'api_v1.pull_stream', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:reset-all', 'api_v1.reset_all', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:reset-match', 'api_v1.reset_match', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:reset-players', 'api_v1.reset_players', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:start-next', 'api_v1.start_next', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:stop-follow', 'api_v1.stop_follow', 'OPTIONS,POST'),
    ('/api/v1/scoreboards/<int:n>:swap-teams', 'api_v1.swap_teams', 'OPTIONS,POST'),
    # The settings page (ADR-005 S4ae).
    ('/api/v1/settings', 'api_v1.get_settings', 'GET,HEAD,OPTIONS'),
    ('/api/v1/settings/general', 'api_v1.settings_general_update', 'OPTIONS,PATCH'),
    ('/api/v1/settings/post-template', 'api_v1.settings_post_template_update', 'OPTIONS,PATCH'),
    ('/api/v1/settings/hotkeys', 'api_v1.settings_hotkeys_update', 'OPTIONS,PATCH'),
    ('/api/v1/settings/language', 'api_v1.settings_language_update', 'OPTIONS,PATCH'),
    ('/api/v1/settings/network', 'api_v1.settings_network_update', 'OPTIONS,PATCH'),
    ('/api/v1/sets', 'api_v1.get_sets', 'GET,HEAD,OPTIONS'),
    ('/api/v1/sets/<setId>', 'api_v1.get_match', 'GET,HEAD,OPTIONS'),
    # The shell request's ticket: the shared view's own fetches only
    # (ADR-005 S-final SF-5a-1, WebAccess.SHELL).
    ('/api/v1/shell-session', 'api_v1.get_shell_session', 'GET,HEAD,OPTIONS'),
    ('/api/v1/state', 'api_v1.state', 'GET,HEAD,OPTIONS'),
    ('/api/v1/stats/overlays', 'api_v1.get_stats_overlays', 'GET,HEAD,OPTIONS'),
    ('/api/v1/stats/overlays/selected', 'api_v1.select_stats_overlay', 'OPTIONS,PUT'),
    ('/api/v1/status', 'api_v1.get_status', 'GET,HEAD,OPTIONS'),
    ('/api/v1/stream', 'api_v1.stream_update', 'OPTIONS,PUT'),
    ('/api/v1/stream/channels', 'api_v1.get_stream_channels', 'GET,HEAD,OPTIONS'),
    ('/api/v1/stream/channels', 'api_v1.stream_channel_add', 'OPTIONS,POST'),
    ('/api/v1/stream/channels/<int:index>', 'api_v1.stream_channel_delete', 'DELETE,OPTIONS'),
    ('/api/v1/stream/channels/<int:index>', 'api_v1.stream_channel_update', 'OPTIONS,PUT'),
    ('/api/v1/stream/org', 'api_v1.stream_org_reset', 'DELETE,OPTIONS'),
    ('/api/v1/stream/org/<kind>', 'api_v1.stream_org_import', 'OPTIONS,PUT'),
    ('/api/v1/result', 'api_v1.get_result', 'GET,HEAD,OPTIONS'),
    ('/api/v1/result', 'api_v1.result_update', 'OPTIONS,PATCH'),
    ('/api/v1/result/players/<int:slot>', 'api_v1.result_player_update', 'OPTIONS,PATCH'),
    ('/api/v1/result/post', 'api_v1.get_result_post', 'GET,HEAD,OPTIONS'),
    ('/api/v1/result/payload', 'api_v1.get_result_payload', 'GET,HEAD,OPTIONS'),
    ('/api/v1/result/preview', 'api_v1.get_result_preview', 'GET,HEAD,OPTIONS'),
    ('/api/v1/result/teams/<int:slot>', 'api_v1.result_team_update', 'OPTIONS,PATCH'),
    ('/api/v1/result:clear', 'api_v1.result_clear', 'OPTIONS,POST'),
    ('/api/v1/result:generate', 'api_v1.result_generate', 'OPTIONS,POST'),
    ('/api/v1/result:loadStandings', 'api_v1.result_load_standings', 'OPTIONS,POST'),
    ('/api/v1/result:preview', 'api_v1.result_preview', 'OPTIONS,POST'),
    ('/api/v1/result:reorder', 'api_v1.result_reorder', 'OPTIONS,POST'),
    ('/api/v1/result:saveToDb', 'api_v1.result_save_to_db', 'OPTIONS,POST'),
    ('/api/v1/stream/thumbnail', 'api_v1.stream_thumbnail_generate', 'OPTIONS,POST'),
    ('/api/v1/thumbnail', 'api_v1.get_thumbnail', 'GET,HEAD,OPTIONS'),
    ('/api/v1/thumbnail', 'api_v1.thumbnail_update', 'OPTIONS,PATCH'),
    ('/api/v1/thumbnail/background', 'api_v1.thumbnail_background', 'OPTIONS,POST'),
    ('/api/v1/thumbnail/payload', 'api_v1.get_thumbnail_payload', 'GET,HEAD,OPTIONS'),
    ('/api/v1/thumbnail/preview', 'api_v1.get_thumbnail_preview', 'GET,HEAD,OPTIONS'),
    ('/api/v1/thumbnail:generate', 'api_v1.thumbnail_generate', 'OPTIONS,POST'),
    ('/api/v1/thumbnail:preview', 'api_v1.thumbnail_preview', 'OPTIONS,POST'),
    ('/api/v1/thumbnail:reset', 'api_v1.thumbnail_reset', 'OPTIONS,POST'),
    ('/api/v1/stream/thumbnail/options', 'api_v1.get_stream_thumbnail_options', 'GET,HEAD,OPTIONS'),
    ('/api/v1/stream/thumbnail/options', 'api_v1.stream_thumbnail_options_update', 'OPTIONS,PUT'),
    ('/api/v1/tournament', 'api_v1.get_tournament', 'GET,HEAD,OPTIONS'),
    ('/api/v1/tournament', 'api_v1.tournament_clear', 'DELETE,OPTIONS'),
    ('/api/v1/tournament', 'api_v1.tournament_load', 'OPTIONS,POST'),
    ('/api/v1/tournament/hivee-key', 'api_v1.tournament_hivee_key_clear', 'DELETE,OPTIONS'),
    ('/api/v1/tournament/hivee-key', 'api_v1.tournament_hivee_key_set', 'OPTIONS,PUT'),
    ('/api/v1/tournament/info', 'api_v1.tournament_info_update', 'OPTIONS,PATCH'),
    ('/api/v1/tournament/media', 'api_v1.tournament_media_reset', 'DELETE,OPTIONS'),
    ('/api/v1/tournament/media/<kind>', 'api_v1.tournament_media_import', 'OPTIONS,PUT'),
    ('/api/v1/tournament/media/fetch', 'api_v1.tournament_media_fetch', 'OPTIONS,POST'),
    ('/api/v1/tournament/phases', 'api_v1.get_tournament_phases', 'GET,HEAD,OPTIONS'),
    ('/api/v1/tournament/phases:refresh', 'api_v1.tournament_phases_refresh', 'OPTIONS,POST'),
    ('/api/v1/tournament/sets', 'api_v1.get_tournament_sets', 'GET,HEAD,OPTIONS'),
    ('/api/v1/tournament/sets:cancel', 'api_v1.tournament_sets_cancel', 'OPTIONS,POST'),
    ('/api/v1/tournament/sets:refresh', 'api_v1.tournament_sets_refresh', 'OPTIONS,POST'),
    ('/api/v1/tournament/stations', 'api_v1.get_tournament_stations', 'GET,HEAD,OPTIONS'),
    ('/api/v1/tournament/stations:refresh', 'api_v1.tournament_stations_refresh', 'OPTIONS,POST'),
    ('/api/v1/top8', 'api_v1.top8_update', 'OPTIONS,PATCH'),
    ('/api/v1/top8/players/<int:slot>', 'api_v1.top8_player_update', 'OPTIONS,PATCH'),
    ('/api/v1/top8/scores', 'api_v1.top8_scores_apply', 'OPTIONS,POST'),
    ('/api/v1/top8/scores', 'api_v1.top8_scores_reset', 'DELETE,OPTIONS'),
    ('/api/v1/variants', 'api_v1.get_variants', 'GET,HEAD,OPTIONS'),
]

# The plugins' v1 routes (ADR-009 D4): src/AutonaPluginApi.py's, added to
# the v1 blueprint by bootstrap_core() (RegisterPluginRoutes) before either
# shell's web server registers it -- so not in the blueprint as imported
# (test_api_v1_route_ledger leaves them out, test_plugin_route_ledger reads
# them off the same call). One set of routes for every plugin.
EXPECTED_PLUGIN_ROUTES = [
    ('/api/v1/plugins', 'api_v1.get_plugins', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>/icon', 'api_v1.get_plugin_icon', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>', 'api_v1.get_plugin', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>/settings', 'api_v1.plugin_settings_update', 'OPTIONS,PATCH'),
    ('/api/v1/plugins/<plugin_id>:reload', 'api_v1.plugin_reload', 'OPTIONS,POST'),
    ('/api/v1/plugins/inputs/<kind>', 'api_v1.get_plugin_input_choices', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>/runs', 'api_v1.plugin_run_create', 'OPTIONS,POST'),
    ('/api/v1/plugins/<plugin_id>/runs', 'api_v1.get_plugin_runs', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>/runs/<run_id>', 'api_v1.get_plugin_run', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>/runs/<run_id>:cancel', 'api_v1.plugin_run_cancel', 'OPTIONS,POST'),
    ('/api/v1/plugins/<plugin_id>/runs/<run_id>/log', 'api_v1.get_plugin_run_log', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>/runs/<run_id>/artifacts/<no>', 'api_v1.get_plugin_run_artifact', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>/runs/<run_id>/artifacts/<no>:reveal', 'api_v1.plugin_run_artifact_reveal', 'OPTIONS,POST'),
    ('/api/v1/plugins/dev', 'api_v1.get_plugin_dev', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/dev', 'api_v1.plugin_dev_update', 'OPTIONS,PATCH'),
    ('/api/v1/plugins/dev/folders', 'api_v1.plugin_dev_folder_add', 'OPTIONS,POST'),
    ('/api/v1/plugins/dev/folders/<folder_id>', 'api_v1.plugin_dev_folder_remove', 'DELETE,OPTIONS'),
    ('/api/v1/plugins/actions', 'api_v1.get_plugin_actions', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>/secrets/<key>', 'api_v1.plugin_secret_update', 'OPTIONS,PUT'),
    ('/api/v1/plugins/<plugin_id>/secrets/<key>', 'api_v1.plugin_secret_delete', 'DELETE,OPTIONS'),
    ('/api/v1/plugins/uploads', 'api_v1.plugin_upload_zip', 'OPTIONS,POST'),
    ('/api/v1/plugins/uploads/<upload_id>', 'api_v1.plugin_upload_drop', 'DELETE,OPTIONS'),
    ('/api/v1/plugins/installs', 'api_v1.plugin_install_create', 'OPTIONS,POST'),
    ('/api/v1/plugins/installs/<install_id>', 'api_v1.get_plugin_install', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/installs/<install_id>:consent', 'api_v1.plugin_install_consent', 'OPTIONS,POST'),
    ('/api/v1/plugins/installs/<install_id>:cancel', 'api_v1.plugin_install_cancel', 'OPTIONS,POST'),
    ('/api/v1/plugins/<plugin_id>:enable', 'api_v1.plugin_enable', 'OPTIONS,POST'),
    ('/api/v1/plugins/<plugin_id>:disable', 'api_v1.plugin_disable', 'OPTIONS,POST'),
    ('/api/v1/plugins/<plugin_id>/removal', 'api_v1.get_plugin_removal', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>:remove', 'api_v1.plugin_remove', 'OPTIONS,POST'),
    ('/api/v1/plugins/listing', 'api_v1.get_plugin_listing', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins:checkUpdates', 'api_v1.plugin_updates_check', 'OPTIONS,POST'),
    ('/api/v1/plugins/<plugin_id>/hooks', 'api_v1.get_plugin_hooks', 'GET,HEAD,OPTIONS'),
    ('/api/v1/plugins/<plugin_id>/hooks/<job_id>/<on>', 'api_v1.plugin_hook_update', 'OPTIONS,PUT'),
    ('/api/v1/plugins/<plugin_id>/hooks/<job_id>/<on>:sample', 'api_v1.plugin_hook_sample', 'OPTIONS,POST'),
]

# SocketIO handlers, all on the default namespace "/".
EXPECTED_EVENTS = [
    'characters',
    'clear_all',
    'connect',
    'crew_member_stock',
    'crew_set_active',
    'current_game',
    'games',
    'get_comms',
    'get_match',
    'get_set',
    'get_sets',
    'get_swap',
    'load_commentator_from_tag',
    'load_player_from_tag',
    'load_set',
    'match_names',
    'open_set',
    'playerdb',
    'program-state-update',
    'program_state',
    'pull_stream',
    'reset_match',
    'reset_players',
    'reset_scores',
    'score',
    'set',
    'set_tournament',
    'states',
    'stats_history_sets',
    'stats_last_sets',
    'stats_recent_sets',
    'stats_upset_factor',
    'swap_teams',
    'team_color',
    'team_scoredown',
    'team_scoreup',
    'update_bracket',
    'update_commentary',
    'update_game',
    'update_team',
    'variants',
]

# Everything the factory configures besides the rules themselves. CORS
# installs `cors_after_request`; `log_request` / `log_response` are the
# before/after hooks that used to carry a redundant @staticmethod;
# `guard_request` is the ADR-005 S3a access guard (src/core/WebAccess.py).
EXPECTED_CLASS_HANDLERS = {
    # SocketIO handlers that must stay reachable as WebServer attributes,
    # because something outside the factory reaches them by name:
    #   ws_program_state    -> on_big_change calls it through the flusher, and
    #                          WebServer.ws_program_state() calls in-module
    #   ws_get_characters   -> ws_game_changed, which both shells connect
    #                          to their loader's announcement
    #                          (bootstrap.wire_web_server)
    #   on_playerdb_change  -> bootstrap.wire_web_server:
    #                          AutonaPlayerDB.signals.db_updated
    # Turning any of these into a closure inside _build_web_app() raises
    # AttributeError at Window construction, i.e. at every launch.
    "ws_program_state",
    "ws_get_characters",
    "on_playerdb_change",
    # Not registered on a route/event, but called by name from handlers or
    # from Autona.py / StateManager wiring.
    "ws_emit",
    "on_program_state_update",
    "on_big_change",
    "_authorize_designer_request",
    "_authorize_designer_import_request",
    # The ADR-005 S3a guard, reached from guard_request / ws_on / ws_connect
    # inside the factory and from file_request (src/WebRoutes/Files.py).
    "_guard_http_request",
    "_authorize_ws_connection",
    "_ws_guard",
    "_log_static_refusal",
    "_flush_pending_deltas",
    "_adaptive_debounce_sec",
}

EXPECTED_EXTRA = {
    "blueprints": [],
    "static_url_path": None,
    "static_folder_tail": "None",
    "config_CORS_HEADERS": "Content-Type",
    "socketio_async_mode": "threading",
    "socketio_default_exception_handler": "ws_on_error",
    "socketio_exception_handlers": [],
    "before_request_funcs": {"None": ["guard_request", "log_request"]},
    "after_request_funcs": {
        "None": ["cors_after_request", "frame_ancestors", "log_response",
                 "own_process", "shell_redirect"]},
}

_DUMP_SCRIPT = r'''
import importlib
import json
import sys

sys.dont_write_bytecode = True

mod = importlib.import_module("src.AutonaWebServer")
WebServer = mod.WebServer

# The whole point of Step 3e: importing the module builds nothing.
assert WebServer.app is None, "import built WebServer.app"
assert WebServer.socketio is None, "import built WebServer.socketio"
# ADR-005 S3e-9: the desktop's actions object is gone; the shell operations
# are AutonaWebOperations' registrations.
assert not hasattr(WebServer, "actions"), "WebServer.actions is back"

from qtpy.QtWidgets import QApplication
assert QApplication.instance() is None, "import created a QApplication"

app, socketio = mod._build_web_app()

routes = sorted(
    (str(r.rule), r.endpoint, ",".join(sorted(r.methods)))
    for r in app.url_map.iter_rules()
)

events = []
server = getattr(socketio, "server", None)
if server is not None:
    for ns, handlers in getattr(server, "handlers", {}).items():
        events.extend((ns, name) for name in handlers)
# Handlers queue on the SocketIO object only when no server exists yet; they
# would silently never fire, so surface them instead of ignoring them.
for entry in getattr(socketio, "handlers", []):
    events.append((entry[0], "QUEUED:" + entry[1]))
events.sort()

deh = getattr(socketio, "default_exception_handler", None)
extra = {
    "blueprints": sorted(app.blueprints.keys()),
    "static_url_path": app.static_url_path,
    "static_folder_tail": str(app.static_folder).replace("\\", "/").split("/")[-1],
    "config_CORS_HEADERS": app.config.get("CORS_HEADERS"),
    "socketio_async_mode": getattr(socketio, "async_mode", None),
    "socketio_default_exception_handler": deh.__name__ if deh else None,
    "socketio_exception_handlers": sorted(
        getattr(socketio, "exception_handlers", {}).keys()),
    "before_request_funcs": {
        str(k): sorted(f.__name__ for f in v)
        for k, v in app.before_request_funcs.items()},
    "after_request_funcs": {
        str(k): sorted(f.__name__ for f in v)
        for k, v in app.after_request_funcs.items()},
}

class_handlers = sorted(
    name for name in sys.argv[1].split(",") if callable(getattr(WebServer, name, None))
)

print("<<<LEDGER>>>" + json.dumps(
    {"routes": routes, "events": events, "extra": extra,
     "class_handlers": class_handlers}))
'''

# Same seeding as tests/test_import_side_effects.py; see its docstring.
_SEED_FILES = [
    "src/i18n/mapping.json",
    "assets/data_countries.json",
]
_SEED_DIRS = [
    "assets/ngword",
]


def _seed_cwd(tmp_path):
    (tmp_path / "user_data").mkdir()

    for rel in _SEED_FILES:
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PROJECT_ROOT / rel, dest)

    for rel in _SEED_DIRS:
        shutil.copytree(PROJECT_ROOT / rel, tmp_path / rel)

    query_dir = tmp_path / "src" / "TournamentDataProvider"
    query_dir.mkdir(parents=True, exist_ok=True)
    for query_file in (SRC_ROOT / "TournamentDataProvider").glob("StartGG*Query.txt"):
        shutil.copyfile(query_file, query_dir / query_file.name)


def _dump_ledger(tmp_path):
    _seed_cwd(tmp_path)

    env = dict(os.environ)
    env["QT_API"] = "pyside6"
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")

    result = subprocess.run(
        [sys.executable, "-B", "-c", _DUMP_SCRIPT,
         ",".join(sorted(EXPECTED_CLASS_HANDLERS))],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"ledger dump failed\nstdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}")

    marker = "<<<LEDGER>>>"
    assert marker in result.stdout, f"no ledger in output:\n{result.stdout}"
    return json.loads(result.stdout.split(marker, 1)[1])


def test_webserver_route_and_event_ledger(tmp_path):
    ledger = _dump_ledger(tmp_path)

    routes = [tuple(r) for r in ledger["routes"]]
    assert routes == sorted(EXPECTED_ROUTES), (
        "URL rules changed.\n"
        f"missing: {sorted(set(EXPECTED_ROUTES) - set(routes))}\n"
        f"unexpected: {sorted(set(routes) - set(EXPECTED_ROUTES))}")

    events = [tuple(e) for e in ledger["events"]]
    expected_events = sorted(("/", name) for name in EXPECTED_EVENTS)
    assert events == expected_events, (
        "SocketIO events changed.\n"
        f"missing: {sorted(set(expected_events) - set(events))}\n"
        f"unexpected: {sorted(set(events) - set(expected_events))}")

    assert ledger["extra"] == EXPECTED_EXTRA

    missing = EXPECTED_CLASS_HANDLERS - set(ledger["class_handlers"])
    assert not missing, (
        "these must stay callable WebServer attributes (see the set's "
        f"comment); they are no longer reachable: {sorted(missing)}")


def test_api_v1_route_ledger():
    # In-process: importing src.AutonaApiV1 only declares the Blueprint
    # (tests/test_import_side_effects.py), and registering it on a bare app
    # is all WebServer.__init__ does with it.
    from flask import Flask

    from src.AutonaApiV1 import api_v1

    app = Flask(__name__)
    app.register_blueprint(api_v1)
    # The plugins' routes are on it once bootstrap_core() ran in this
    # process (the session's harness) and not otherwise: left out here,
    # pinned by test_plugin_route_ledger.
    plugins = {endpoint for _rule, endpoint, _methods in EXPECTED_PLUGIN_ROUTES}
    routes = sorted(
        (str(r.rule), r.endpoint, ",".join(sorted(r.methods)))
        for r in app.url_map.iter_rules()
        if r.endpoint.startswith("api_v1.") and r.endpoint not in plugins
    )
    assert routes == sorted(EXPECTED_API_V1_ROUTES), (
        "/api/v1 routes changed.\n"
        f"missing: {sorted(set(EXPECTED_API_V1_ROUTES) - set(routes))}\n"
        f"unexpected: {sorted(set(routes) - set(EXPECTED_API_V1_ROUTES))}")


def test_plugin_route_ledger():
    # The wiring's call (WebServer.__init__) on a v1 blueprint of its own:
    # the session's api_v1 keeps the parts the harness gave it.
    from flask import Blueprint, Flask

    from src.AutonaPluginApi import PluginApiDeps, RegisterPluginRoutes

    blueprint = Blueprint("api_v1", __name__, url_prefix="/api/v1")
    RegisterPluginRoutes(blueprint, PluginApiDeps())
    app = Flask(__name__)
    app.register_blueprint(blueprint)
    routes = sorted(
        (str(r.rule), r.endpoint, ",".join(sorted(r.methods)))
        for r in app.url_map.iter_rules()
        if r.endpoint.startswith("api_v1.")
    )
    assert routes == sorted(EXPECTED_PLUGIN_ROUTES), (
        "/api/v1/plugins routes changed.\n"
        f"missing: {sorted(set(EXPECTED_PLUGIN_ROUTES) - set(routes))}\n"
        f"unexpected: {sorted(set(routes) - set(EXPECTED_PLUGIN_ROUTES))}")
    # No plugin route shares a URL and method with a v1 route of the
    # blueprint itself.
    assert not ({(rule, methods) for rule, _e, methods in EXPECTED_PLUGIN_ROUTES}
                & {(rule, methods) for rule, _e, methods in EXPECTED_API_V1_ROUTES})


def test_plugin_routes_added_after_registration_are_refused_by_name():
    # A blueprint an app already registered takes no rule (Flask's own
    # message names no plugin): the wiring's mistake is said as one. Called
    # again once its routes are there, it only hands them the new parts.
    from flask import Blueprint, Flask

    from src.AutonaPluginApi import PluginApiDeps, RegisterPluginRoutes

    late = Blueprint("api_v1", __name__, url_prefix="/api/v1")
    Flask(__name__).register_blueprint(late)
    with pytest.raises(RuntimeError, match="RegisterPluginRoutes before"):
        RegisterPluginRoutes(late, PluginApiDeps())

    early = Blueprint("api_v1", __name__, url_prefix="/api/v1")
    RegisterPluginRoutes(early, PluginApiDeps())
    Flask(__name__).register_blueprint(early)
    again = PluginApiDeps()
    RegisterPluginRoutes(early, again)
    from src import AutonaPluginApi
    assert getattr(early, AutonaPluginApi._BOUND_ATTRIBUTE).deps is again


# ── Access classification (ADR-005 S3a) ──────────────────────────────────
# src/core/WebAccess.py classifies every endpoint and event as READ / WRITE /
# PLAYERDB / DESIGNER / STATIC; the server guards WRITE and PLAYERDB. The
# ledgers above are pinned against the live app, so comparing the tables to
# them covers every route and event the server really registers: a new one
# fails here until it is classified (an unclassified one would be guarded
# like a write, but silently).


def _ledger_endpoints():
    return ({endpoint for _rule, endpoint, _methods in EXPECTED_ROUTES}
            | {endpoint for _rule, endpoint, _methods in EXPECTED_API_V1_ROUTES}
            | {endpoint for _rule, endpoint, _methods in EXPECTED_PLUGIN_ROUTES})


def test_every_route_is_classified():
    from src.core import WebAccess

    endpoints = _ledger_endpoints()
    assert set(WebAccess.ROUTE_ACCESS) == endpoints, (
        f"unclassified: {sorted(endpoints - set(WebAccess.ROUTE_ACCESS))}; "
        f"stale:{sorted(set(WebAccess.ROUTE_ACCESS) - endpoints)}")


def test_every_event_is_classified():
    from src.core import WebAccess

    events = set(EXPECTED_EVENTS)
    assert set(WebAccess.EVENT_ACCESS) == events, (
        f"unclassified: {sorted(events - set(WebAccess.EVENT_ACCESS))}; "
        f"stale:{sorted(set(WebAccess.EVENT_ACCESS) - events)}")


def test_the_classification_follows_the_rules():
    from src.core import WebAccess

    access = WebAccess.ROUTE_ACCESS
    # /api/v1: the method says it (spec: GET reads, POST / PATCH operate),
    # but for the player database's rows, real names in them, which are
    # PLAYERDB as /playerdb is (ADR-005 S4m), the result's X post, whose
    # handles come from there (S4q), the Board's file paths, which name the
    # operator's account (S4s), a board's values not published yet (S4u), and
    # the Board's "show in Explorer", which opens a window on this PC and is
    # for this PC alone (S4s), and a board's X post, made from those values as
    # its button makes it (S4x), and the settings page's port / LAN access,
    # languages and hotkeys, which are this PC's to change (S4ae; its general
    # switches are a plain write), and the guides' connection (this PC's
    # folders), this PC's alone too (SF-3a; their API catalogue is a plain
    # read).
    playerDatabase = {"api_v1.get_players", "api_v1.get_player_entrants",
                      "api_v1.get_commentary_roster",
                      "api_v1.get_result_post", "api_v1.get_board_files",
                      "api_v1.get_scoreboard_pending",
                      "api_v1.get_scoreboard_post",
                      # The thumbnail's live preview payload (ADR-008 D7
                      # R2): the state with its unpublished edits, as the
                      # pending board.
                      "api_v1.get_thumbnail_payload",
                      # The result's (R4): the renderer's whole input,
                      # guarded as the thumbnail's.
                      "api_v1.get_result_payload"}
    thisPc = {"api_v1.reveal_board_file",
              "api_v1.settings_network_update",
              "api_v1.settings_language_update",
              "api_v1.settings_hotkeys_update",
              "api_v1.get_connection",
              # The asset list, whose read may fetch from GitHub (SF-3b).
              "api_v1.get_asset_packs",
              # The archive clipper's reads (ADR-006 A1, D7): the answers
              # name this PC's paths.
              "api_v1.get_archive_status", "api_v1.get_archive_jobs",
              "api_v1.get_archive_job",
              # The job's video and a set's frame (A3), as the job.
              "api_v1.get_archive_video", "api_v1.get_archive_frame",
              # The review (A4): the results name players, as the job's.
              "api_v1.get_archive_review", "api_v1.get_archive_chapters",
              # The match log's days (ADR-006 A5): tournament names.
              "api_v1.get_archive_match_logs",
              # The title templates (A6): the aliases name players; a set's
              # thumbnail, as its frame.
              "api_v1.get_archive_templates", "api_v1.get_archive_template",
              "api_v1.get_archive_thumb",
              # A game's skins (A6: a set's colours), as the other reads.
              "api_v1.get_archive_characters",
              # The worker's install (A7): what is installed, the latest
              # release, the install's state.
              "api_v1.get_archive_worker"}
    # The access token, read and replaced: this PC's own request carrying
    # the secret the shell adds to the shared view's fetches (SF-4a-1). The
    # asset job's state, the jobs, the upload and the games folder's reveal
    # likewise (SF-4b-1), the shell request's ticket (SF-5a-1), the
    # picked folder's import (SF-5a-2) and the archive clipper's writes
    # (ADR-006 A1: a job runs a process and downloads onto this PC, the
    # work folder moves where it writes; A4: the review's save writes into
    # the job's folder, the export cuts the video onto this PC; A5: the
    # results' preparation, as the job's creation it feeds; A6: the
    # templates' writes go to user_data/, the titles' preview starts the
    # worker, the thumbnails are drawn and written into the job's folder;
    # A7: the worker's install downloads a program and replaces its folder
    # in Autona's).
    shell = {"api_v1.get_access_token", "api_v1.access_token_regenerate",
             "api_v1.get_assets_job", "api_v1.upload_assets_zip",
             "api_v1.drop_asset_upload", "api_v1.import_assets_zip",
             "api_v1.import_assets_folder",
             "api_v1.install_asset_packs", "api_v1.cancel_assets_job",
             "api_v1.reveal_games_folder", "api_v1.get_shell_session",
             "api_v1.archive_settings_update", "api_v1.archive_job_create",
             "api_v1.get_archive_preview",
             "api_v1.archive_job_cancel", "api_v1.archive_job_resume",
             "api_v1.archive_job_reanalyze",
             "api_v1.archive_review_update", "api_v1.archive_job_export",
             "api_v1.archive_results_prepare",
             "api_v1.archive_template_update",
             "api_v1.archive_template_delete",
             "api_v1.archive_template_duplicate",
             "api_v1.archive_titles_preview",
             "api_v1.archive_thumbs_generate",
             "api_v1.archive_worker_install",
             "api_v1.archive_worker_cancel",
             # The layout kit (ADR-008 L2): a new folder in layout/ (the
             # overlays' origin), its AI text and a window on this PC.
             "api_v1.create_layout", "api_v1.get_layout_ai_prompt",
             "api_v1.reveal_layout_folder", "api_v1.reveal_layouts_folder"}
    for _rule, endpoint, methods in EXPECTED_API_V1_ROUTES:
        expected = WebAccess.READ if "GET" in methods.split(",") else WebAccess.WRITE
        if endpoint in playerDatabase:
            expected = WebAccess.PLAYERDB
        if endpoint in thisPc:
            expected = WebAccess.THIS_PC
        if endpoint in shell:
            expected = WebAccess.SHELL
        assert access[endpoint] == expected, endpoint
    # The plugins' (ADR-009 D4): the list and the icon THIS_PC (ids and
    # enumerations, a checked png), everything else SHELL -- what a third
    # party wrote, programs run, secrets stored.
    for _rule, endpoint, _methods in EXPECTED_PLUGIN_ROUTES:
        expected = (WebAccess.THIS_PC
                    if endpoint in {"api_v1.get_plugins",
                                    "api_v1.get_plugin_icon"}
                    else WebAccess.SHELL)
        assert access[endpoint] == expected, endpoint
    assert len(EXPECTED_PLUGIN_ROUTES) == 35
    assert WebAccess.THIS_PC in WebAccess.GUARDED
    assert WebAccess.SHELL in WebAccess.GUARDED
    # No Socket.IO event is the shell's (a connection's grant is not a
    # request's header).
    assert WebAccess.SHELL not in WebAccess.EVENT_ACCESS.values()
    # A legacy route that takes a body changes something.
    for _rule, endpoint, methods in EXPECTED_ROUTES:
        if "POST" in methods.split(",") and not endpoint.startswith("designer_"):
            assert access[endpoint] == WebAccess.WRITE, endpoint
        if endpoint.startswith("designer_"):
            assert access[endpoint] == WebAccess.DESIGNER, endpoint
    # The player DB is personal data on both channels.
    assert access["playerdb"] == WebAccess.PLAYERDB
    assert WebAccess.EVENT_ACCESS["playerdb"] == WebAccess.PLAYERDB
    # A Socket.IO event and the legacy route it mirrors agree, where both
    # exist under one name.
    for event, kind in WebAccess.EVENT_ACCESS.items():
        if event in access and not event.startswith("get_"):
            assert access[event] == kind, event
    # The counts the S3a inventory found (legacy 29 writes of 43, Socket.IO
    # 26 of 41, v1 18 of 31), plus the Commentary page's 5 writes and 2
    # reads (ADR-005 S4b: v1 23 of 38), the Stream page's 8 writes and 2
    # reads (S4e: v1 31 of 48), the Event page's 6 writes and 1 read
    # (S4g: v1 37 of 55), the Top 8 page's 4 writes and 1 read (S4i: v1
    # 41 of 60) and the Statistics page's 1 write and 1 read (S4k: v1 42 of
    # 62), the Stats Display Settings page's 1 write and 1 read (S4l: v1 43
    # of 64), the player list's 3 writes and 2 reads of the player DB
    # (S4m: v1 46 of 69), the match thumbnail's 5 writes and 2 reads (S4o: v1
    # 51 of 76) and the tournament result's 9 writes, 2 reads and the X post's
    # text, guarded like the player DB its handles come from (S4q: v1 60 of 88),
    # and the Board's file paths and its "show in Explorer", neither of them a
    # plain read or write (S4s: v1 60 of 90), and the SCORE page's 4 writes, a
    # read and the pending values, guarded for the unpublished edits they carry
    # (S4u: v1 64 of 96), and the set selection's 4 fetches and the follow's 2
    # writes, with its 4 reads: tags and entrant names, as get_set already reads
    # (S4v: v1 70 of 106), and a crew member's 2 writes, the crew board's X post
    # and what its combos offer (S4w: v1 72 of 110), and the battle format's
    # switch and read, with the X post guarded now that boards 1/2 answer it
    # from their unpublished values (S4x: v1 73 of 112), and the SCORE page's
    # field, character row and match bar writes (S4z: v1 76 of 115), and the
    # settings page's read, its general write and its three this-PC writes
    # (S4ae: v1 77 of 120), less the game tracker's write and read, removed
    # with it (S4ac-4: v1 76 of 118), the status' read (S-final SF-2: v1 76 of
    # 119), and the guides' catalogue read and their connection's this-PC read
    # (S-final SF-3a: v1 76 of 121), and the asset packs' list read and the
    # job's this-PC read (S-final SF-3b: v1 76 of 123), and the access
    # token's read and regeneration, the shell's (S-final SF-4a-1: v1 76 of
    # 125), and the asset upload, its drop, the ZIP import, the install, the
    # job's cancel and the games folder's reveal, the shell's, with the
    # job's read moved there (S-final SF-4b-1: v1 76 of 131), and the shell
    # request's ticket, the shell's (S-final SF-5a-1: v1 76 of 132), and
    # the picked folder's import, the shell's (S-final SF-5a-2: v1 76 of
    # 133), and the archive clipper's 3 reads, this PC's, and 4 writes, the
    # shell's (ADR-006 A1: v1 76 of 140), and the preview's video and frame
    # reads, this PC's (A3: v1 76 of 142), and the review's read, this PC's,
    # its save and the export, the shell's (A4: v1 76 of 145), and the
    # match log's days, this PC's, and the results' preparation, the
    # shell's (A5: v1 76 of 147), and the title templates' 2 reads and a
    # set's thumbnail, this PC's, the templates' 3 writes, the titles'
    # preview and the thumbnails' drawing, the shell's (A6: v1 76 of 155),
    # and the worker's install read, this PC's, its install and cancel, the
    # shell's (A7: v1 76 of 158), and a job's reanalysis, the shell's (v1
    # 76 of 159), and a game's skins for a set's colours, this PC's (A6: v1
    # 76 of 160), and the layout kit's creation, AI text and folder reveal,
    # the shell's (ADR-008 L2: v1 76 of 163), and the thumbnail's live
    # preview payload, a read guarded as the pending board (ADR-008 D7 R2:
    # v1 76 of 164), and the stream's chapters, this PC's (v1 76 of 166),
    # the Hivee API key's save and removal (v1 78 of 168), the post
    # templates and scoreboard discard (v1 80 of 171), and the caster
    # roster's protected read, save and delete (v1 82 of 174), plus the
    # archive compatibility preview (SHELL), and the prepared match's start
    # (v1 83 of 176).
    # A change here is a change of the policy.
    # (The render's held images, ADR-007 D4, are a class of their own.)
    legacy = [e for _r, e, _m in EXPECTED_ROUTES
              if not e.startswith("designer_")
              and access[e] not in (WebAccess.STATIC, WebAccess.RENDER_ASSET)]
    assert len(legacy) == 43
    assert sum(access[e] == WebAccess.WRITE for e in legacy) == 29
    assert sum(k == WebAccess.WRITE
               for k in WebAccess.EVENT_ACCESS.values()) == 26
    assert sum(access[e] == WebAccess.WRITE
               for _r, e, _m in EXPECTED_API_V1_ROUTES) == 83
    assert len(EXPECTED_API_V1_ROUTES) == 176


def test_an_unknown_endpoint_or_event_is_guarded():
    from src.core import WebAccess

    assert WebAccess.RouteAccess("not_a_route") == WebAccess.WRITE
    assert WebAccess.EventAccess("not_an_event") == WebAccess.WRITE
