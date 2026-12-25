"""Who may use which part of the web server (ADR-005 S3a).

The web server (src/AutonaWebServer.py, src/AutonaApiV1.py) used to serve
every file below the working directory and accept every operation from
anyone who could reach the port. This module is the policy that closes that
surface; the server only asks it questions. It decides six things:

* **Which files are served** (StaticPath). Only what the overlays, the Web UI
  and the state's image paths load: layout/, assets/, web/build/, out/ and
  the image folders of user_data/. settings.json, local_players.json and the
  rest of user_data/ are not.
* **Which requests need the token** (ROUTE_ACCESS / EVENT_ACCESS +
  Authorize). Reads are open to anyone who can reach the port -- OBS on a
  second PC keeps reading the overlays without one. Writes and the player DB
  (personal data) need, from another computer, the token kept in
  settings.json (``general.webserver_token``).
* **Which requests count as "from this computer".** A request from this
  computer needs no token -- from the loopback or from one of this PC's own
  LAN addresses (a URL with the LAN IP opened here), and not relayed by a
  proxy (``X-Forwarded-For`` / ``Forwarded`` / ``X-Real-IP``: a local
  reverse proxy or tunnel forwards other computers' requests from the
  loopback). But every page open in a browser here is such a request, so
  without a token a write must also be addressed to this server under one of
  its own names (``Host``: a loopback name or a LAN address, at the port it
  listens on -- not a DNS-rebound name) and come from its own pages:
  ``Sec-Fetch-Site`` other than ``same-origin`` / ``none`` and a foreign
  ``Origin`` are refused (CSRF). Non-browser clients (Companion, Stream
  Deck, curl, requests) send neither header and are unaffected.
* **Which requests are the desktop's shared view's own** (SHELL, ADR-005
  S-final SF-4a): this PC's own request that also carries the secret the
  shell adds to the shared view's fetches (IssueShellSecret). Every page of
  this origin passes as this PC's own request, so only that secret keeps
  the access token -- and the game asset jobs and upload (SF-4b-1), the
  shell request's ticket (IssueShellTicket, SF-5a-1) and the archive
  clipper's writes (ADR-006 A1) -- from them. The archive editor the
  desktop opens in a browser has its own, narrower grant below.
* **What the preview listener serves** (PreviewServes, ADR-005 S-final
  SF-8a): the second port the shared view's design previews load from
  serves only what a layout reads, and never writes -- decided before any
  of the above, token or not. The off-screen renders are drawn there too
  (ADR-007 D4), and it alone serves the files a render holds (RENDER_ASSET,
  core/RenderAssets).
* **That no other page frames this server's own** (FramedElsewhere,
  FRAME_ANCESTORS; the SF-8a review): a preview's script would otherwise
  navigate its frame -- or frame anew -- to this server's port, and run as
  this server's page there.

A request that carries the right token passes all of it: the token is never
sent by a browser on its own (it is not a cookie), so a page that sends it
was given it by the user, and the request is not a forgery. That is what
lets the Web UI keep working under any address of this PC (a second network
card, a host name) once it has the token.

The Designer token (/api/designer/*, loopback only) and the Figma pairing
code are separate mechanisms with their own guards (AutonaDesignerService);
they are classified DESIGNER here and left alone.

Core module: no Qt (tests/test_core_qt_free.py), no Flask, and nothing
happens at import time -- the token is read, or issued and saved, on first
use (Token()), and then kept in memory: only RegenerateToken() changes it.
The shell's secret is made on the shell's first ask (IssueShellSecret()),
the shell request's ticket on GET /api/v1/shell-session's first answer
(IssueShellTicket()).
"""

import hmac
import ipaddress
import re
import secrets
import threading
from typing import NamedTuple
from urllib.parse import unquote, urljoin, urlsplit

from loguru import logger

from .SettingsManager import SettingsManager, SettingsUnreadable


# ── Access classes ──────────────────────────────────────────────────────
READ = "read"            # anyone who can reach the port
WRITE = "write"          # token from another computer; CSRF-checked
PLAYERDB = "playerdb"    # the player DB: personal data, guarded like WRITE
DESIGNER = "designer"    # /api/designer/*: Designer token / pairing code
STATIC = "static"        # files: StaticPath()'s allowlist
# Opens something on this PC's screen (the Board page's "show in Explorer"):
# only this PC's own requests, the token does not open it (THIS_PC_ONLY).
THIS_PC = "this_pc"
# Only the desktop's shared view (ADR-005 S-final SF-4a): a THIS_PC request
# that also carries the shell's secret (SHELL_HEADER), which the shell adds
# to the shared view's own fetches only. THIS_PC alone cannot keep a secret
# -- every same-origin page (a layout/ page, in OBS or a browser) passes as
# this PC's own request -- so the access token is served here.
SHELL = "shell"
# A file an off-screen render holds for its page (core/RenderAssets; ADR-007
# D4): served on the preview listener alone, while the render holds it. This
# server's own port answers it like a missing file (the route's handler).
RENDER_ASSET = "render_asset"

# The classes Authorize() guards.
GUARDED = frozenset({WRITE, PLAYERDB, THIS_PC, SHELL})

# Every Flask endpoint, by its endpoint name. tests/test_webserver_routes.py
# checks that this table and the route ledger name the same endpoints, so a
# new route has to be classified here before its test passes. An endpoint
# missing from the table is guarded like a write (RouteAccess), never open.
#
# Legacy GET routes that change something are WRITE although they are GETs:
# what counts is the effect (a Stream Deck button pastes the URL), not the
# method. get_thumbnail renders the board and writes the image to out/, so
# it is WRITE too.
ROUTE_ACCESS = {
    # ── legacy (deprecated, frozen) ──
    "program_state": READ,
    "post_score": WRITE,
    "team_scoreup": WRITE,
    "team_scoredown": WRITE,
    "team_color": WRITE,
    "crew_member_stockup": WRITE,
    "crew_member_stockdown": WRITE,
    "crew_set_active": WRITE,
    "get_route": READ,
    "set_route": WRITE,
    "post_display_option": WRITE,
    "set_team_data": WRITE,
    "set_commentary_data": WRITE,
    "set_game": WRITE,
    "get_games": READ,
    "get_current_game": READ,
    "get_match_names": READ,
    "get_characters": READ,
    "get_variants": READ,
    "swap_teams": WRITE,
    "get_swap": READ,
    "open_sets": WRITE,
    "pull_stream_set": WRITE,
    "stats_recent_sets": WRITE,
    "stats_upset_factor": WRITE,
    "stats_last_sets": WRITE,
    "stats_history_sets": WRITE,
    "reset_scores": WRITE,
    "reset_match": WRITE,
    "reset_players": WRITE,
    "clear_all": WRITE,
    "get_thumbnail": WRITE,
    "get_sets": READ,
    "get_match": READ,
    "get_comms": READ,
    "load_set": WRITE,
    "get_set": READ,
    "playerdb": PLAYERDB,
    "update_bracket": WRITE,
    "load_player_from_tag": WRITE,
    "load_commentator_from_tag": WRITE,
    "set_tournament": WRITE,
    "get_states": READ,
    # ── /api/designer (own guards) ──
    "designer_list_projects": DESIGNER,
    "designer_load_project": DESIGNER,
    "designer_delete_project": DESIGNER,
    "designer_save_project": DESIGNER,
    "designer_pairing_code": DESIGNER,
    "designer_regenerate_pairing_code": DESIGNER,
    "designer_receive_import": DESIGNER,
    "designer_get_import": DESIGNER,
    "designer_latest_import": DESIGNER,
    # ── entry page and files ──
    "web_index": STATIC,
    "file_request": STATIC,
    # The off-screen render's held images (ADR-007 D4): the preview's alone.
    "render_asset": RENDER_ASSET,
    # ── /api/v1 (GET = READ, POST / PATCH / PUT / DELETE = WRITE) ──
    "api_v1.state": READ,
    "api_v1.health": READ,
    # What the app is busy with (ADR-005 S-final SF-2): status codes, counts
    # and a game's codename, as the footer shows anyone at the PC.
    "api_v1.get_status": READ,
    # The format in force, as health's activeBoard; the switch (ADR-005 S4x).
    "api_v1.get_battle_format": READ,
    "api_v1.battle_format_set": WRITE,
    "api_v1.get_scoreboard": READ,
    # The live values, 反映 or not: edits not published yet (real names among
    # them) are not for whoever can reach the port (ADR-005 S4u).
    "api_v1.get_scoreboard_pending": PLAYERDB,
    # Which station it follows and the set it loaded last, an id: the legacy
    # get_set answers that as READ too (ADR-005 S4v).
    "api_v1.get_scoreboard_follow": READ,
    # A board's X post (the crew board's since ADR-005 S4w, boards 1/2 since
    # S4x), as its button builds it: from the live values, 反映 or not, as
    # the button reads them -- guarded as the pending values are (S4x; it was
    # READ for the crew board, whose values are never held).
    "api_v1.get_scoreboard_post": PLAYERDB,
    # What start.gg shows anyone: tags and entrant names, never a real name
    # (SetSelectionService.SetRow).
    "api_v1.get_tournament_phases": READ,
    "api_v1.get_tournament_sets": READ,
    "api_v1.get_tournament_stations": READ,
    "api_v1.get_games": READ,
    "api_v1.get_current_game": READ,
    "api_v1.get_match_names": READ,
    "api_v1.get_match_name_candidates": READ,
    "api_v1.get_characters": READ,
    "api_v1.get_variants": READ,
    "api_v1.get_sets": READ,
    "api_v1.get_match": READ,
    "api_v1.get_commentary": READ,
    "api_v1.get_country_states": READ,
    "api_v1.get_layouts": READ,
    "api_v1.get_board_files": PLAYERDB,
    "api_v1.get_commentary_options": READ,
    "api_v1.get_commentary_roster": PLAYERDB,
    "api_v1.get_selected_layout": READ,
    "api_v1.get_stream_channels": READ,
    "api_v1.get_stream_thumbnail_options": READ,
    "api_v1.get_thumbnail": READ,
    "api_v1.get_thumbnail_preview": READ,
    # The live preview's payload: the state with its unpublished edits, as
    # the pending board.
    "api_v1.get_thumbnail_payload": PLAYERDB,
    # The result's: the renderer's whole input (its config's images among
    # it), guarded as the thumbnail's is, so a browser without the token
    # falls back to the preview image the same way.
    "api_v1.get_result_payload": PLAYERDB,
    "api_v1.get_result": READ,
    # Handles from the player DB.
    "api_v1.get_result_post": PLAYERDB,
    "api_v1.get_result_preview": READ,
    "api_v1.get_tournament": READ,
    "api_v1.get_analysis": READ,
    "api_v1.get_stats_overlays": READ,
    # The settings page's (ADR-005 S4ae): an allow-list that names neither
    # the access token nor the pairing code (core's AppSettings / HotkeyRules).
    "api_v1.get_settings": READ,
    "api_v1.get_countries": READ,
    # The local player database, real names included: as /playerdb, not READ
    # (ADR-005 S4m).
    "api_v1.get_players": PLAYERDB,
    "api_v1.get_player_entrants": PLAYERDB,
    "api_v1.player_save": WRITE,
    "api_v1.player_delete": WRITE,
    "api_v1.player_load": WRITE,
    "api_v1.player_clear": WRITE,
    "api_v1.player_swap": WRITE,
    "api_v1.crew_member_update": WRITE,
    "api_v1.crew_member_stock_adjust": WRITE,
    "api_v1.score_adjust": WRITE,
    "api_v1.score_reset": WRITE,
    "api_v1.stats_refresh": WRITE,
    "api_v1.swap_teams": WRITE,
    "api_v1.apply_changes": WRITE,
    "api_v1.team_color": WRITE,
    "api_v1.set_update": WRITE,
    "api_v1.score_set": WRITE,
    "api_v1.player_update": WRITE,
    # The card's own inputs and the match bar's, one request each (ADR-005
    # S4z): writes of the board, as PATCH players / set.
    "api_v1.player_fields_update": WRITE,
    "api_v1.player_character_update": WRITE,
    "api_v1.match_update": WRITE,
    "api_v1.display_options_update": WRITE,
    "api_v1.clear": WRITE,
    "api_v1.reset_all": WRITE,
    "api_v1.discard_changes": WRITE,
    "api_v1.reset_players": WRITE,
    "api_v1.reset_match": WRITE,
    "api_v1.load_set": WRITE,
    "api_v1.pull_stream": WRITE,
    "api_v1.start_next": WRITE,
    "api_v1.follow": WRITE,
    "api_v1.stop_follow": WRITE,
    "api_v1.tournament_phases_refresh": WRITE,
    "api_v1.tournament_sets_refresh": WRITE,
    "api_v1.tournament_sets_cancel": WRITE,
    "api_v1.tournament_stations_refresh": WRITE,
    "api_v1.tournament_load": WRITE,
    "api_v1.game_set": WRITE,
    "api_v1.bracket_refresh": WRITE,
    "api_v1.commentary_update": WRITE,
    "api_v1.commentary_reorder": WRITE,
    "api_v1.commentary_player": WRITE,
    "api_v1.commentary_roster_save": WRITE,
    "api_v1.commentary_roster_delete": WRITE,
    "api_v1.select_layout": WRITE,
    "api_v1.reveal_board_file": THIS_PC,
    "api_v1.colors_update": WRITE,
    "api_v1.stream_update": WRITE,
    "api_v1.stream_channel_add": WRITE,
    "api_v1.stream_channel_update": WRITE,
    "api_v1.stream_channel_delete": WRITE,
    "api_v1.stream_org_import": WRITE,
    "api_v1.stream_org_reset": WRITE,
    "api_v1.stream_thumbnail_options_update": WRITE,
    "api_v1.stream_thumbnail_generate": WRITE,
    "api_v1.thumbnail_update": WRITE,
    "api_v1.thumbnail_reset": WRITE,
    "api_v1.thumbnail_background": WRITE,
    "api_v1.thumbnail_preview": WRITE,
    "api_v1.thumbnail_generate": WRITE,
    "api_v1.result_update": WRITE,
    "api_v1.result_player_update": WRITE,
    "api_v1.result_team_update": WRITE,
    "api_v1.result_reorder": WRITE,
    "api_v1.result_clear": WRITE,
    "api_v1.result_load_standings": WRITE,
    "api_v1.result_save_to_db": WRITE,
    "api_v1.result_preview": WRITE,
    "api_v1.result_generate": WRITE,
    "api_v1.tournament_clear": WRITE,
    # A Hivee community API key: written, never read back (GET /tournament
    # says whether one is saved).
    "api_v1.tournament_hivee_key_set": WRITE,
    "api_v1.tournament_hivee_key_clear": WRITE,
    "api_v1.tournament_info_update": WRITE,
    "api_v1.tournament_media_import": WRITE,
    "api_v1.tournament_media_reset": WRITE,
    "api_v1.tournament_media_fetch": WRITE,
    "api_v1.analysis_refresh": WRITE,
    "api_v1.select_stats_overlay": WRITE,
    # The settings page's saves (ADR-005 S4ae). The general switches and the
    # default colours are an operator's, as the other pages' writes. The
    # port, LAN access, the languages and the hotkeys are this PC's: they
    # decide who can reach the server, what the program shows, and which
    # keys it takes from every other app on this PC -- not for another
    # computer to change, token or not.
    "api_v1.settings_general_update": WRITE,
    "api_v1.settings_post_template_update": WRITE,
    "api_v1.settings_network_update": THIS_PC,
    "api_v1.settings_language_update": THIS_PC,
    "api_v1.settings_hotkeys_update": THIS_PC,
    # The guides' (ADR-005 S-final SF-3a; the API / Companion / OBS windows,
    # React pages in SF-4a). The catalogue is the reference anyone may read.
    # The connection names the install folder (out/) and is for the guides
    # on this PC, as the windows were. The access token is SHELL (SF-4a-1):
    # as THIS_PC a same-origin page -- any layout/ page, in OBS or a browser
    # -- would pass as this PC's own request and read it.
    "api_v1.get_api_catalog": READ,
    "api_v1.get_connection": THIS_PC,
    "api_v1.get_access_token": SHELL,
    "api_v1.access_token_regenerate": SHELL,
    # The shell request's ticket (ADR-005 S-final SF-5a-1): what the shared
    # view's page puts in its window.open of /web/shell-request. SHELL for
    # the token's reason: a same-origin layout/ page would pass THIS_PC.
    "api_v1.get_shell_session": SHELL,
    # The game asset packs (ADR-005 S-final SF-3b; the "Add game assets"
    # window, a React page in SF-4b). The list -- the upstream index and
    # what is installed -- names no local path, but reading it may fetch
    # the index from GitHub, which a LAN device or the preview listener
    # must not set off. The rest is SHELL (SF-4b-1): the last job's state
    # (it may name this PC's paths), the ZIP upload (gigabytes onto this
    # PC's disk), the jobs that write user_data/games (the picked folder's
    # import too, SF-5a-2) and their cancel, and the games folder's reveal
    # (a window on this PC) -- THIS_PC lets this origin's layout/ pages
    # through, so they take the secret the shell hands only to the shared
    # view (headless: 403).
    "api_v1.get_asset_packs": THIS_PC,
    "api_v1.get_assets_job": SHELL,
    "api_v1.upload_assets_zip": SHELL,
    "api_v1.drop_asset_upload": SHELL,
    "api_v1.import_assets_zip": SHELL,
    "api_v1.import_assets_folder": SHELL,
    "api_v1.install_asset_packs": SHELL,
    "api_v1.cancel_assets_job": SHELL,
    "api_v1.reveal_games_folder": SHELL,
    # The layout kit (ADR-008 D2): making a design writes a new folder into
    # layout/, served on the overlays' origin, and opening its folder is a
    # window on this PC -- THIS_PC would let this origin's layout/ pages make
    # and open them. Its AI text is read by the same lists alone.
    "api_v1.create_layout": SHELL,
    "api_v1.get_layout_ai_prompt": SHELL,
    "api_v1.reveal_layout_folder": SHELL,
    # Opening layout/ itself (Help & Settings menu): the same window on this PC.
    "api_v1.reveal_layouts_folder": SHELL,
    # The archive clipper (ADR-006 A1, D7). The answers name this PC's
    # paths and files: never a LAN device, not with the token, not the
    # preview listener. The reads (the status, the jobs, a job) are
    # THIS_PC. The writes are SHELL, as the asset jobs are: a job
    # downloads any URL onto this PC's disk and runs a process, the work
    # folder moves where it writes -- not for this origin's layout/ pages,
    # which THIS_PC lets through. The desktop can also hand off the editor
    # to the local browser (ARCHIVE_EDITOR_ROUTES).
    "api_v1.get_archive_status": THIS_PC,
    "api_v1.archive_settings_update": SHELL,
    "api_v1.get_archive_jobs": THIS_PC,
    "api_v1.archive_job_create": SHELL,
    "api_v1.get_archive_job": THIS_PC,
    "api_v1.archive_job_cancel": SHELL,
    "api_v1.archive_job_resume": SHELL,
    # A job's analysis run again with results: it runs the worker, as a
    # resume does.
    "api_v1.archive_job_reanalyze": SHELL,
    # The preview's files (ADR-006 A3): the job's video and a set's frame,
    # THIS_PC as the job they belong to -- the page opened in this PC's
    # browser (a video the shared view cannot play: H.264) plays them too.
    "api_v1.get_archive_video": THIS_PC,
    # A short compatibility preview starts the worker's FFmpeg.
    "api_v1.get_archive_preview": SHELL,
    "api_v1.get_archive_frame": THIS_PC,
    # The review and the export (ADR-006 A4): the review is read as the
    # job is (THIS_PC); saving it and starting the export (the worker cuts
    # files into the job's folder) are the shell's, as the job's writes.
    # The export's cancel is the job's (archive_job_cancel).
    "api_v1.get_archive_review": THIS_PC,
    "api_v1.get_archive_chapters": THIS_PC,
    "api_v1.archive_review_update": SHELL,
    "api_v1.archive_job_export": SHELL,
    # The results (ADR-006 A5): their preparation is the shell's, as the
    # job's start it comes before (it asks start.gg for any event); the
    # match log's days (dates, tournament names, counts) are THIS_PC, as
    # the archive's other reads.
    "api_v1.archive_results_prepare": SHELL,
    "api_v1.get_archive_match_logs": THIS_PC,
    # The title templates and the thumbnails (ADR-006 A6): the templates
    # and a set's thumbnail are read as the jobs are (THIS_PC); saving,
    # duplicating, deleting a template (user_data/), the titles' preview
    # (it runs the worker) and drawing the thumbnails (files into the job's
    # folder) are the shell's, as the job's writes.
    "api_v1.get_archive_templates": THIS_PC,
    "api_v1.get_archive_template": THIS_PC,
    "api_v1.archive_template_update": SHELL,
    "api_v1.archive_template_delete": SHELL,
    "api_v1.archive_template_duplicate": SHELL,
    "api_v1.archive_titles_preview": SHELL,
    "api_v1.archive_thumbs_generate": SHELL,
    "api_v1.get_archive_thumb": THIS_PC,
    # The colours a set's thumbnail may draw its characters in (a game's
    # skins and their icons): read as the archive's other reads.
    "api_v1.get_archive_characters": THIS_PC,
    # The worker's install (ADR-006 A7): what is installed and the latest
    # release are read as the status is (THIS_PC); the install (it
    # downloads a program and replaces the worker's folder in Autona's) and
    # its cancel are the shell's, as the job's writes.
    "api_v1.get_archive_worker": THIS_PC,
    "api_v1.archive_worker_install": SHELL,
    "api_v1.archive_worker_cancel": SHELL,
    # The plugins (ADR-009 D4; src/AutonaPluginApi.py, registered onto the
    # v1 blueprint by bootstrap_core()). The list (ids and enumerations
    # only: no reason, error, path or history) and a plugin's icon (a
    # checked png) are THIS_PC, so a plain browser and the headless shell
    # can see what is installed. Everything else is SHELL, stricter than
    # the archive's reads: a plugin's details, settings and secrets, its
    # runs, their logs and artifacts and its hooks carry what a third party
    # wrote (players' names, paths, errors), and the writes run programs,
    # store secrets and change this PC's plugins. Headless and a plain
    # browser get 403; the desktop's shared view reaches them.
    "api_v1.get_plugins": THIS_PC,
    "api_v1.get_plugin_icon": THIS_PC,
    "api_v1.get_plugin": SHELL,
    "api_v1.plugin_settings_update": SHELL,
    "api_v1.plugin_reload": SHELL,
    "api_v1.get_plugin_input_choices": SHELL,
    "api_v1.plugin_run_create": SHELL,
    "api_v1.get_plugin_runs": SHELL,
    "api_v1.get_plugin_run": SHELL,
    "api_v1.plugin_run_cancel": SHELL,
    "api_v1.get_plugin_run_log": SHELL,
    "api_v1.get_plugin_run_artifact": SHELL,
    "api_v1.plugin_run_artifact_reveal": SHELL,
    "api_v1.get_plugin_dev": SHELL,
    "api_v1.plugin_dev_update": SHELL,
    "api_v1.plugin_dev_folder_add": SHELL,
    "api_v1.plugin_dev_folder_remove": SHELL,
    "api_v1.get_plugin_actions": SHELL,
    "api_v1.plugin_secret_update": SHELL,
    "api_v1.plugin_secret_delete": SHELL,
    "api_v1.plugin_upload_zip": SHELL,
    "api_v1.plugin_upload_drop": SHELL,
    "api_v1.plugin_install_create": SHELL,
    "api_v1.get_plugin_install": SHELL,
    "api_v1.plugin_install_consent": SHELL,
    "api_v1.plugin_install_cancel": SHELL,
    "api_v1.plugin_enable": SHELL,
    "api_v1.plugin_disable": SHELL,
    "api_v1.get_plugin_removal": SHELL,
    "api_v1.plugin_remove": SHELL,
    "api_v1.get_plugin_listing": SHELL,
    "api_v1.plugin_updates_check": SHELL,
    "api_v1.get_plugin_hooks": SHELL,
    "api_v1.plugin_hook_update": SHELL,
    "api_v1.plugin_hook_sample": SHELL,
    "api_v1.colors_tournament_update": WRITE,
    "api_v1.top8_player_update": WRITE,
    "api_v1.top8_update": WRITE,
    "api_v1.top8_scores_apply": WRITE,
    "api_v1.top8_scores_reset": WRITE,
}

# Every Socket.IO event on "/". Same rule as ROUTE_ACCESS (pinned against the
# event ledger; an unlisted event is guarded like a write). `connect` is READ:
# every client may connect and receive the state; the connect handler records
# whether the connection may also write (see Authorize).
EVENT_ACCESS = {
    "connect": READ,
    "program_state": READ,
    "program-state-update": READ,
    "games": READ,
    "current_game": READ,
    "match_names": READ,
    "characters": READ,
    "variants": READ,
    "get_swap": READ,
    "get_sets": READ,
    "get_match": READ,
    "get_comms": READ,
    "get_set": READ,
    "states": READ,
    "playerdb": PLAYERDB,
    "score": WRITE,
    "team_scoreup": WRITE,
    "team_scoredown": WRITE,
    "team_color": WRITE,
    "crew_member_stock": WRITE,
    "crew_set_active": WRITE,
    "set": WRITE,
    "update_team": WRITE,
    "update_commentary": WRITE,
    "update_game": WRITE,
    "swap_teams": WRITE,
    "open_set": WRITE,
    "pull_stream": WRITE,
    "stats_recent_sets": WRITE,
    "stats_upset_factor": WRITE,
    "stats_last_sets": WRITE,
    "stats_history_sets": WRITE,
    "reset_scores": WRITE,
    "reset_match": WRITE,
    "reset_players": WRITE,
    "clear_all": WRITE,
    "load_set": WRITE,
    "update_bracket": WRITE,
    "load_player_from_tag": WRITE,
    "load_commentator_from_tag": WRITE,
    "set_tournament": WRITE,
}


def RouteAccess(endpoint):
    """The access class of a Flask endpoint; unknown ones are WRITE."""
    return ROUTE_ACCESS.get(endpoint, WRITE)


def EventAccess(event):
    """The access class of a Socket.IO event; unknown ones are WRITE."""
    return EVENT_ACCESS.get(event, WRITE)


# ── Static files ────────────────────────────────────────────────────────
# What the overlays (layout/), the Web UI (web/build/, its fonts and icons in
# assets/), the file:// fallback (out/program_state.json) and the state's
# image paths (./assets/..., ./user_data/games/..., team / sponsor logos,
# avatars, custom flags, the tournament banner) load over HTTP. Compared
# case-insensitively: the Windows filesystem serves /User_Data/... too.
STATIC_DIRECTORIES = (
    "layout",
    "assets",
    "web/build",
    "out",
    "user_data/games",
    "user_data/team_logo",
    "user_data/sponsor_logo",
    "user_data/player_avatar",
    "user_data/additional_flag",
)
STATIC_FILES = (
    "user_data/tournament_banner.png",
)

_STATIC_DIRECTORY_PARTS = tuple(tuple(d.split("/")) for d in STATIC_DIRECTORIES)


def StaticPath(filename):
    """The served path for ``filename``, or None when it is not served.

    ``filename`` is the URL path below ``/`` as Flask decoded it. The answer
    is the same path, normalized (``/`` separators, no empty or ``.``
    segments), when it lies in one of STATIC_DIRECTORIES or is one of
    STATIC_FILES. Refused outright, before any comparison: ``..`` segments,
    absolute paths, backslash tricks (they are separators on Windows, so
    they are read as such), drive letters and NTFS streams (any ``:``) and
    NUL. A segment Windows would read differently (``layout.``, a short
    ``8.3`` name) does not equal an allowed name, so it is refused too: the
    comparison only ever lets a path *into* an allowed folder.
    """
    if not isinstance(filename, str) or not filename:
        return None
    path = filename.replace("\\", "/")
    if "\x00" in path or ":" in path or path.startswith("/"):
        return None
    parts = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    folded = tuple(part.lower() for part in parts)
    for directory in _STATIC_DIRECTORY_PARTS:
        if len(folded) > len(directory) and folded[:len(directory)] == directory:
            return "/".join(parts)
    if "/".join(folded) in STATIC_FILES:
        return "/".join(parts)
    return None


# ── The preview listener (ADR-005 S-final SF-8a) ────────────────────────
# The shared view's design previews (web/src/CommentaryPage/DesignPane.tsx)
# load the overlay from a second listener of the server, on a port of its
# own: another origin, so a layout's script there is not this server's page
# (it cannot reach the shared view's DOM, nor pass as this PC's own request
# -- a same-origin frame did both). The server marks what arrives there
# (AutonaWebServer.PreviewGate) and serves of it only what a layout reads,
# refused before Authorize(): a request to that port would otherwise pass as
# this server's own page (OwnOrigins() of the port it arrived on), token or
# not. Nothing here is a second table: the routes are ROUTE_ACCESS's READ
# ones of /api/v1, the files StaticPath()'s narrowed, the Socket.IO events
# EVENT_ACCESS's READ ones (the connection is read-only).
PREVIEW_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# The /api/v1 blueprint's endpoints (src/AutonaApiV1.py's api_v1). The
# legacy READ routes are not served there: deprecated, and no layout of the
# app reads them.
V1_ENDPOINT_PREFIX = "api_v1."
# Of the served files, what a layout loads: its own folder and the state's
# image paths -- not the Web UI (web/build/, the pages of the shared view)
# and, of out/, only the state file the overlays read
# (layout/include/globals.js's TSHProgramPath("out/program_state.json")).
PREVIEW_STATIC_DIRECTORIES = tuple(
    directory for directory in STATIC_DIRECTORIES
    if directory.split("/")[0] in ("layout", "assets", "user_data"))
PREVIEW_STATIC_FILES = STATIC_FILES + ("out/program_state.json",)

_PREVIEW_DIRECTORY_PARTS = tuple(
    tuple(d.split("/")) for d in PREVIEW_STATIC_DIRECTORIES)


def PreviewStaticPath(filename):
    """StaticPath(``filename``) when the preview listener serves it, else
    None: in PREVIEW_STATIC_DIRECTORIES or one of PREVIEW_STATIC_FILES."""
    served = StaticPath(filename)
    if served is None:
        return None
    folded = tuple(served.lower().split("/"))
    for directory in _PREVIEW_DIRECTORY_PARTS:
        if len(folded) > len(directory) and folded[:len(directory)] == directory:
            return served
    if "/".join(folded) in PREVIEW_STATIC_FILES:
        return served
    return None


def PreviewServes(endpoint, method, filename=None):
    """Whether the preview listener serves a request: a read (GET / HEAD /
    OPTIONS) of an /api/v1 READ endpoint, of a file PreviewStaticPath()
    serves (a STATIC endpoint with its ``filename``; the Web UI's entry
    pages have none), or of a render's held file (RENDER_ASSET, whose handler
    says whether one is held). Everything else -- GUARDED, DESIGNER, /web,
    the legacy routes, an unmatched URL -- is not."""
    if method not in PREVIEW_METHODS or not isinstance(endpoint, str):
        return False
    access = RouteAccess(endpoint)
    if access == RENDER_ASSET:
        return True
    if access == STATIC:
        return filename is not None and PreviewStaticPath(filename) is not None
    return endpoint.startswith(V1_ENDPOINT_PREFIX) and access == READ


# ── No frame of another page's (ADR-005 S-final SF-8a review) ───────────
# The preview's origin does not keep its script there: the sandbox
# ("allow-scripts allow-same-origin") lets a frame navigate itself
# (location.href) and frame anew (<iframe src>, a real origin too), and the
# port of this server's own is in document.referrer. A layout's script that
# reaches this server's port so runs as one of its pages: the shared view's
# DOM next door, the writes without the token. So this server's port shows
# its responses in no frame another page asked for: a request whose
# Sec-Fetch-Dest is a frame (FRAME_DESTINATIONS) and whose Sec-Fetch-Site is
# anything but same-origin / none is refused (FRAMED_ELSEWHERE) -- the
# preview origin is same-site (another port of the same host), a LAN page's
# preview same-site as well, a page elsewhere cross-site -- whatever it asks
# for (a layout, the Web UI, a picture), before the access rules. The
# preview listener itself is not held to it: its pages are what the shared
# view frames. Unaffected: this server's own pages framing its own
# (same-origin), a document opened directly (OBS's browser source, a link:
# Sec-Fetch-Dest document), and every client that sends no Sec-Fetch-*
# (Companion, curl, an older browser). Not the mode: an <object> / <embed>
# may be fetched no-cors and still show a document of this origin.
FRAME_DESTINATIONS = frozenset({
    "iframe", "frame", "embed", "object", "fencedframe"})
# What this server's responses carry (not the preview listener's), for
# what FramedElsewhere cannot see: a browser that sends no Sec-Fetch-*, and
# a frame inside a preview's frame, whose ancestors include the preview's
# origin whatever it sent.
FRAME_ANCESTORS = "frame-ancestors 'self'"
# The refusal's own: shown in no frame at all (not even in the shared
# view's, where frame-ancestors 'self' would let it), and in a sandbox, so
# it never becomes a document of this server's origin in the frame.
REFUSED_FRAME_POLICY = "sandbox; frame-ancestors 'none'"

# ── A template package's files (ADR-008 D7 R2) ──────────────────────────
# A thumbnail / result template sends nothing anywhere (ADR-007 論点3 = A).
# The off-screen renderer's request filter enforces it there; the Web UI's
# live preview frames the template in a browser, where no filter is. So every
# file of a template package's folder (LayoutCatalog.IsTemplateFolder) is
# served, on both ports, with this policy: the page reads its own origin (and
# data: / blob:) and nothing else, makes no worker and frames nothing. Its
# own script, inline or eval'd, runs (the templates are the operator's).
# What it does not stop: the frame navigating itself elsewhere (a CSP has no
# navigate-to), and WebRTC (as in the renderer). Added beside any other
# policy, never replacing it.
TEMPLATE_CONTENT_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "media-src 'self' data: blob:; "
    "connect-src 'self'; "
    "worker-src 'none'; "
    "frame-src 'none'; "
    "child-src 'none'; "
    "object-src 'none'; "
    "form-action 'none'; "
    "base-uri 'self'")


def FramedElsewhere(fetchDest, fetchSite):
    """Whether a request asks for this server's response in another page's
    frame: ``Sec-Fetch-Dest`` (``fetchDest``) one of FRAME_DESTINATIONS and
    ``Sec-Fetch-Site`` (``fetchSite``) neither ``same-origin`` nor ``none``.
    False when either header is absent."""
    if not isinstance(fetchDest, str) or not isinstance(fetchSite, str):
        return False
    return (fetchDest.strip().lower() in FRAME_DESTINATIONS
            and fetchSite.strip().lower() not in _AMBIENT_FETCH_SITES)


# ── React panels (ADR-005 S4) ───────────────────────────────────────────
# The desktop panels moved to React, served at /web/<panel>: web_index
# answers these names with the Web UI's page and any other with 404. The
# page is a file like /web (STATIC): what it then does through the API is
# held to the rules above -- no token from this PC (the desktop's embedded
# view, AutonaWebPanelHost), the token from another computer. The Web UI
# routes the same names (web/src/PanelShell/registry.tsx; the two lists
# are compared by tests/test_web_access.py). "shell-check" is the empty page
# that checks the panel shell itself (S4a); "commentary" is the caster
# line-up (S4b); "setup" is 事前設定 (the tournament, the battle format and the
# stream channels in one page: S4g's 大会情報 and S4e's 配信設定 merged, with the
# sidebar header's tournament / game / battle format / modded content);
# "top8" is the Top 8 display settings (S4i); "stats" is 統計情報, the
# tournament's match list included (S4k);
# "statsPreview" is 統計情報表示設定 (S4l); "effects" is 演出設定 (the winner popup);
# "playerBrowser" is 選手リスト (S4n); "thumbnail" is サムネイル (S4p);
# "result" is 大会リザルト (S4r); "board" is スコアボード設定 (S4s);
# "scoreboard" is スコアボード入力 (S4aa); "settings" is 設定 (S4af: the Help &
# Settings menu's, not a sidebar item); "api" / "companion" / "obs" are the
# API reference & tester and the Companion and OBS guides, "about" is About
# Autona (S-final SF-4a-2: the menu's too, the Qt windows until then); "assets" is
# Add game assets (SF-4b-2: the menu's too); "archive" is the archive
# clipper (ADR-006 A1; a sidebar item always since A7: the page installs
# its worker); "plugins" is the plugins page (ADR-009 D4: the sidebar's
# 4th section's last item).
# /web/app/<panel> serves the same
# names (S-final SF-5a-3: the page inside the Web UI's AppShell, its
# navigation, header and footer): web_index's rule too, the same check.
WEB_PANELS = frozenset({
    "shell-check",
    "commentary",
    "setup",
    "top8",
    "stats",
    "statsPreview",
    "effects",
    "playerBrowser",
    "thumbnail",
    "result",
    "board",
    "scoreboard",
    "settings",
    "api",
    "companion",
    "obs",
    "about",
    "assets",
    "archive",
    "plugins",
})


def IsWebPanel(name):
    """Whether /web/``name`` (and /web/app/``name``) is a React panel's
    page."""
    return isinstance(name, str) and name in WEB_PANELS


class RefusalLog:
    """Whether a refusal is the first of its kind (a warning) or a repeat.

    A browser source retries a missing file on every reload and a Stream
    Deck button may be pressed all evening; one warning per key keeps the
    log readable. The set is bounded: past ``limit`` keys every refusal is a
    repeat (the caller logs those at debug), and the overflow is said once.
    """

    def __init__(self, limit=256):
        self._lock = threading.Lock()
        self._seen = set()
        self._limit = limit
        self._overflowed = False

    def First(self, key):
        with self._lock:
            if key in self._seen:
                return False
            if len(self._seen) >= self._limit:
                if not self._overflowed:
                    self._overflowed = True
                    logger.warning(
                        "webserver: too many distinct entries; "
                        "further ones are logged at debug level")
                return False
            self._seen.add(key)
            return True


# ── Token ───────────────────────────────────────────────────────────────
TOKEN_SETTING = "general.webserver_token"
TOKEN_HEADER = "X-Autona-Token"
TOKEN_QUERY = "token"
# What Token() keeps when found in settings.json: token_urlsafe's alphabet
# (it travels in ?token= unescaped), long enough to be a secret. Anything
# else -- a hand-edited blank or a short word -- is replaced.
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{16,256}")
# A supplied value longer than this is not compared (bounded work).
_TOKEN_MAX_INPUT = 512

_tokenLock = threading.Lock()
# The token in use, once read from settings.json or issued; "" when there is
# none to use (see _LoadToken). Kept in memory so that settings.json being
# unreadable or edited later never changes it behind the user's back: only
# RegenerateToken() does. Not kept while the launch could not read
# settings.json (None: asked again), since a later write reads it again
# (SettingsManager.loadFailed turns False) and the token is then known.
_token = None
# Whether the "token unknown" warning was logged (Token() asks again on
# every request while settings.json is unread).
_unknownWarned = False
# Bumped by every issue. A Socket.IO connection that proved itself with the
# token remembers the generation, so a regenerated token cuts it off at its
# next event instead of at its next reconnect (GrantStillValid).
_tokenGeneration = 0


def Token():
    """The access token: read from settings.json on first use (issued and
    saved there when settings.json has none), then kept.

    "" when there is no usable token -- settings.json could not be read, or
    holds a malformed one. Nothing is issued then (the user's devices hold
    the real one); with no token every guarded LAN request is refused until
    RegenerateToken() (API Settings) issues one -- for a malformed one. For
    an unread one regenerating does not help while the file still cannot be
    opened (nothing is issued that could not be saved). While settings.json
    is unread (SettingsManager.loadFailed) nothing is kept: once a write has
    read it again, the next call reads the token in it -- or issues one,
    when the write moved a corrupt file aside.
    """
    global _token
    with _tokenLock:
        if _token is not None:
            return _token
        token = _LoadToken()
        _token = token
        return "" if token is None else token


def RegenerateToken():
    """Replace the token; the old one stops working at once.

    While settings.json could not be read at launch and still cannot be
    opened, nothing is issued (it could not be saved, and the next launch
    would read the old one): the token in use is returned unchanged, and a
    warning logged."""
    global _token
    with _tokenLock:
        try:
            _token = _IssueToken()
        except SettingsUnreadable as error:
            logger.warning(
                f"webserver: no new access token was issued: {error}")
            token = _token
            return "" if token is None else token
        token = _token
    logger.info("webserver: issued a new access token")
    return token


def TokenGeneration():
    return _tokenGeneration


def _LoadToken():
    # Caller holds _tokenLock. None: unknown for now (not to be kept).
    global _unknownWarned
    with SettingsManager.lock:
        if SettingsManager.loadFailed:
            # settings.json is there but could not be read: it looks empty,
            # but the token in it is the one the user's devices hold.
            # Issuing one now would replace it (SettingsManager would read
            # the file again first, but this decision was made without it).
            if not _unknownWarned:
                _unknownWarned = True
                logger.warning(
                    "webserver: settings.json could not be read, so the "
                    "access token is unknown; requests that need it are "
                    "refused until a save can read settings.json again or "
                    "Autona is restarted (regenerating the token in API "
                    "Settings needs it readable too)")
            return None
        token = SettingsManager.Get(TOKEN_SETTING)
    if token is None:
        logger.info("webserver: issuing the access token (first launch)")
        return _IssueToken()
    if isinstance(token, str) and _TOKEN_PATTERN.fullmatch(token):
        return token
    logger.warning(
        f"webserver: {TOKEN_SETTING} in settings.json is malformed (not a "
        "token Autona issued); requests that need the token are refused "
        "until it is regenerated in API Settings")
    return ""


def _IssueToken():
    # Caller holds _tokenLock. SetMany, not Set: a token that could not be
    # saved is not issued (SettingsUnreadable), never kept in memory only.
    global _tokenGeneration
    token = secrets.token_urlsafe(24)
    SettingsManager.SetMany([(TOKEN_SETTING, token)])
    _tokenGeneration += 1
    return token


def SuppliedTokens(headers, args, auth=None):
    """Every token a request offers, in any of the accepted places.

    ``Authorization: Bearer <token>``, the ``X-Autona-Token`` header, the
    ``?token=`` query parameter, and for a Socket.IO connection its
    ``auth`` payload (``{"token": ...}``). ``headers`` / ``args`` are
    mappings with ``.get`` (Flask's request.headers / request.args).
    """
    found = []
    authorization = (headers.get("Authorization") or "").strip()
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        found.append(value.strip())
    for value in (headers.get(TOKEN_HEADER), args.get(TOKEN_QUERY)):
        if isinstance(value, str) and value.strip():
            found.append(value.strip())
    if isinstance(auth, dict):
        value = auth.get("token")
        if isinstance(value, str) and value.strip():
            found.append(value.strip())
    return found


def TokenMatches(supplied):
    """Whether any of ``supplied`` is the token. Constant-time per value."""
    if not supplied:
        return False
    expected = Token().encode("ascii")
    if not expected:
        return False   # no usable token: nothing matches
    matched = False
    for value in supplied:
        given = (value.encode("utf-8")
                 if isinstance(value, str) and len(value) <= _TOKEN_MAX_INPUT
                 else b"")
        # Bytes: compare_digest refuses non-ASCII str, and the value is
        # whatever the client sent.
        matched |= hmac.compare_digest(given, expected)
    return matched


# ── The shell's secret (ADR-005 S-final SF-4a) ─────────────────────────
# What tells the desktop's shared view from every other page of this
# origin. The shell (src/AutonaWebPanelHost.py) adds it as a request header
# to the shared view's own fetches to /api/v1/ -- the main frame's, on the
# Web UI -- from a page-level request interceptor, so no page script, frame
# or other view ever holds it. Issued once per process on the shell's first
# ask, kept in memory only (not in settings.json, never logged), never at
# import: a shell that never asks (headless) has none, and every SHELL
# request is refused there.
SHELL_HEADER = "X-Autona-Shell"
# A supplied value longer than this is not compared (bounded work; the
# secret is 43 characters).
_SHELL_SECRET_MAX_INPUT = 128

_shellLock = threading.Lock()
_shellSecret = None

# Only the desktop's explicit "Open in browser" hands this to a tab. It is
# independent of the shell secret, the shell ticket and the LAN token. Never
# extend this to unrelated operations, plugin actions or worker installation.
ARCHIVE_HEADER = "X-Autona-Archive"
ARCHIVE_EDITOR_ROUTES = frozenset({
    "api_v1.archive_settings_update", "api_v1.archive_job_create",
    "api_v1.archive_job_cancel", "api_v1.archive_job_resume",
    "api_v1.archive_job_reanalyze", "api_v1.archive_review_update",
    "api_v1.archive_job_export", "api_v1.archive_results_prepare",
    "api_v1.archive_template_update", "api_v1.archive_template_delete",
    "api_v1.archive_template_duplicate", "api_v1.archive_titles_preview",
    "api_v1.archive_thumbs_generate", "api_v1.get_archive_preview",
})
_archiveEditor = None


def IssueArchiveEditor():
    """An editor grant for this run of the desktop app only."""
    global _archiveEditor
    with _shellLock:
        if _archiveEditor is None:
            _archiveEditor = secrets.token_urlsafe(32)
        return _archiveEditor


def ArchiveEditorMatches(value):
    expected = _archiveEditor
    return bool(expected and isinstance(value, str)
                and len(value) == len(expected) and value.isascii()
                and hmac.compare_digest(value, expected))


def IssueShellSecret():
    """The shell's secret: made on the first call, the same for the rest of
    the process. Only the shared view's request interceptor calls this
    (tests/test_web_panel_host.py pins it)."""
    global _shellSecret
    with _shellLock:
        if _shellSecret is None:
            _shellSecret = secrets.token_urlsafe(32)
        return _shellSecret


def ShellSecretMatches(value):
    """Whether ``value`` (the SHELL_HEADER as received) is the shell's
    secret. False when none was issued, and for anything but a non-empty
    ASCII str within the bound. Constant-time."""
    expected = _shellSecret
    if not expected:
        return False
    if (not isinstance(value, str) or not value
            or len(value) > _SHELL_SECRET_MAX_INPUT or not value.isascii()):
        return False
    # Bytes, as TokenMatches: compare_digest refuses non-ASCII str.
    return hmac.compare_digest(value.encode("ascii"), expected.encode("ascii"))


# ── The shell request's ticket (ADR-005 S-final SF-5a-1) ────────────────
# What a shell request carries (src/AutonaWebPanelHost.py's
# ParseShellRequest: the page's window.open of /web/shell-request in a
# click). A value of its own, not the shell's secret: the page's script
# holds it (GET /api/v1/shell-session hands it out, SHELL -- only the shared
# view's own fetches reach it), while the secret never leaves the request
# interceptor. Issued once per process by that route's first answer, kept in
# memory only (not in settings.json, never logged), never at import: the
# headless app never reaches the route (SHELL is always 403 there), so it
# has none, and the shell compares nothing to a ticket never issued.
_shellTicket = None


def IssueShellTicket():
    """The shell request's ticket: made on the first call, the same for the
    rest of the process. Only GET /api/v1/shell-session calls this
    (AutonaWebOperations.get_shell_session; tests/test_web_access.py
    pins it)."""
    global _shellTicket
    with _shellLock:
        if _shellTicket is None:
            _shellTicket = secrets.token_urlsafe(32)
        return _shellTicket


def ShellTicketMatches(value):
    """Whether ``value`` (a shell request's ``ticket``, decoded) is the
    ticket. False when none was issued, and for anything but a non-empty
    ASCII str within the bound (the secret's). Constant-time."""
    expected = _shellTicket
    if not expected:
        return False
    if (not isinstance(value, str) or not value
            or len(value) > _SHELL_SECRET_MAX_INPUT or not value.isascii()):
        return False
    return hmac.compare_digest(value.encode("ascii"), expected.encode("ascii"))


# ── Origins ─────────────────────────────────────────────────────────────
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _Address(value):
    try:
        address = ipaddress.ip_address(value)
    except (TypeError, ValueError):
        return None
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address


def IsLoopback(remote_addr):
    """127.0.0.0/8, ::1 and their IPv4-mapped form. Anything else is not."""
    address = _Address(remote_addr)
    return address is not None and address.is_loopback


def IsThisComputer(remote_addr, localAddresses=()):
    """Whether a peer is this PC: the loopback, or one of ``localAddresses``
    (this PC's own LAN addresses -- a packet from one of them was sent by
    this PC, e.g. a browser here opening the LAN-IP URL)."""
    address = _Address(remote_addr)
    if address is None:
        return False
    if address.is_loopback:
        return True
    return any(address == _Address(local) for local in localAddresses)


# A request relayed by a proxy (a local reverse proxy, a tunnel) reaches us
# from the loopback for a client that may be anywhere: it is not "this PC".
FORWARDING_HEADERS = ("X-Forwarded-For", "Forwarded", "X-Real-IP")


def IsForwarded(headers):
    """Whether ``headers`` (a mapping with case-insensitive ``in``, like
    Flask's request.headers) carry any proxy forwarding header."""
    return any(name in headers for name in FORWARDING_HEADERS)


def NormalizeOrigin(origin):
    """``scheme://host:port`` with the default port spelled out, or None.

    None for anything that is not a tuple origin: ``null`` (sandboxed
    iframes, file:// pages, data: URLs), an empty header, garbage.
    """
    if not isinstance(origin, str):
        return None
    try:
        parts = urlsplit(origin.strip())
        port = parts.port
    except ValueError:
        return None
    # An origin is scheme://host[:port] and nothing else. Userinfo, a path or
    # a query would let "evil@127.0.0.1:5107" read as this server.
    if (parts.username is not None or parts.password is not None
            or parts.path or parts.query or parts.fragment):
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    if port is None:
        port = _DEFAULT_PORTS[scheme]
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}:{port}"


def OwnOrigins(port, extraHosts=()):
    """The origins of this server's own pages: loopback names + ``extraHosts``
    (this PC's LAN addresses), all at ``port`` -- the port the server listens
    on. Also what an ambient request's ``Host`` must be (as ``http://Host``)."""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return frozenset()
    origins = set()
    for host in tuple(LOOPBACK_HOSTS) + tuple(h for h in extraHosts if h):
        normalized = NormalizeOrigin(f"http://{host}:{port}")
        if normalized:
            origins.add(normalized)
    return frozenset(origins)


# ── The decision ────────────────────────────────────────────────────────
UNAUTHENTICATED = "UNAUTHENTICATED"   # 401
FORBIDDEN = "FORBIDDEN"               # 403
INTERNAL = "INTERNAL"                 # 500 (src/ApiV1/Base.py's)

# How a request was let in (Authorize's first value).
GRANT_TOKEN = "token"       # it carried the token
GRANT_AMBIENT = "ambient"   # from this PC, to this server, by its own page

# The Sec-Fetch-Site values an ambient write may carry (an allowlist). No
# header at all (a non-browser client, an older browser) is allowed too.
# same-site is not: it is another origin of the same site, e.g. a page on
# another port of this PC, whose no-cors GETs carry no Origin.
_AMBIENT_FETCH_SITES = ("same-origin", "none")


class Refusal(NamedTuple):
    status: int
    code: str
    message: str
    reason: str   # short, for the log


# A THIS_PC route asked by anything but this PC's own request (GRANT_AMBIENT):
# from another computer, with or without the token, which does not open it.
THIS_PC_ONLY = Refusal(
    403, FORBIDDEN, "this request is only taken from this computer",
    "this_pc_only")

# A SHELL route asked by anything but the shared view's own fetch
# (ShellRefusalReason): another computer, the token, a page of this origin
# without the shell's secret.
SHELL_ONLY = Refusal(
    403, FORBIDDEN, "only the Autona app's own window may ask this",
    "shell_only")

# A redirect the server would have sent to a request that carried the
# shell's secret, to anywhere but this origin's /api/v1/ (ShellRedirect
# Refusal): sent as this instead. The server's own fault, so 500 INTERNAL.
SHELL_REDIRECT = Refusal(
    500, INTERNAL, "internal error", "shell_redirect")

# Whatever the preview listener does not serve (PreviewServes), and every
# write of a Socket.IO connection made there -- token or not: the port is a
# layout's, never this server's own page (ADR-005 S-final SF-8a).
PREVIEW_ONLY = Refusal(
    403, FORBIDDEN,
    "the preview origin is read-only: it serves only what a layout reads",
    "preview_origin")

# A request for this server's response in another page's frame
# (FramedElsewhere; the SF-8a review), token or not.
FRAMED_ELSEWHERE = Refusal(
    403, FORBIDDEN, "this server's pages are not shown in another page's frame",
    "framed_elsewhere")

# A Socket.IO connection let in with a token that has since been replaced.
TOKEN_REPLACED = Refusal(
    401, UNAUTHENTICATED,
    "the token was regenerated; reconnect with the new one", "token_replaced")


def Authorize(*, remoteAddr, tokens, origin, fetchSite, host, ownOrigins,
              localAddresses=(), forwarded=False):
    """``(grant, None)`` when a guarded request may go ahead, else
    ``(None, refusal)``.

    ``tokens`` is SuppliedTokens(); ``origin`` / ``fetchSite`` / ``host`` are
    the ``Origin`` / ``Sec-Fetch-Site`` / ``Host`` headers (None when
    absent); ``ownOrigins`` is OwnOrigins(); ``localAddresses`` are this PC's
    LAN addresses; ``forwarded`` is IsForwarded(). Only call this for
    GUARDED requests -- reads need nothing.

    A request that may go ahead without the token is let in that way
    (GRANT_AMBIENT) even when it also carries the token, so a Socket.IO
    connection from this PC's own page outlives a regenerated token. The
    token is only read when the request needs and offers it.
    """
    refusal = _AmbientRefusal(remoteAddr, origin, fetchSite, host, ownOrigins,
                              localAddresses, forwarded)
    if refusal is None:
        return GRANT_AMBIENT, None
    if tokens and TokenMatches(tokens):
        return GRANT_TOKEN, None
    if tokens and refusal.status == 401:
        return None, Refusal(
            401, UNAUTHENTICATED,
            "invalid token (see API Settings in Autona)", "invalid_token")
    return None, refusal


def _AmbientRefusal(remoteAddr, origin, fetchSite, host, ownOrigins,
                    localAddresses, forwarded):
    """None when a request may write without the token, else why not."""
    if forwarded or not IsThisComputer(remoteAddr, localAddresses):
        return Refusal(
            401, UNAUTHENTICATED,
            "a token is required for this request from another computer "
            "(see API Settings in Autona)",
            "forwarded" if forwarded else "token_required")
    # From this PC. Any page open in a browser here is such a request, so it
    # has to be addressed to this server by one of its own names (a page on
    # a DNS-rebound name sends that name as Host) ...
    if not isinstance(host, str) or NormalizeOrigin(
            f"http://{host.strip()}") not in ownOrigins:
        return Refusal(
            401, UNAUTHENTICATED,
            "a token is required for requests under this host name "
            "(see API Settings in Autona)", "foreign_host")
    # ... and come from one of this server's own pages.
    if isinstance(fetchSite, str):
        site = fetchSite.strip().lower()
        if site not in _AMBIENT_FETCH_SITES:
            return Refusal(
                403, FORBIDDEN, "requests from other sites are not allowed",
                {"cross-site": "cross_site",
                 "same-site": "same_site"}.get(site, "fetch_site"))
    if origin is not None and NormalizeOrigin(origin) not in ownOrigins:
        return Refusal(
            403, FORBIDDEN, "requests from other pages are not allowed",
            "foreign_origin")
    return None


def ShellRefusalReason(grant, refusal, fetchSite, secret, *,
                       endpoint=None, archiveEditor=None):
    """None when a SHELL request may go ahead, else why not (short, for the
    log; the server answers SHELL_ONLY whatever it is).

    ``grant`` / ``refusal`` are Authorize()'s, ``fetchSite`` the
    ``Sec-Fetch-Site`` header and ``secret`` the SHELL_HEADER (None when
    absent). All three hold or it is refused: this PC's own request
    (GRANT_AMBIENT -- the token does not open it, and a LAN device is
    refused even with the secret), a fetch of this origin's own page
    (``same-origin`` exactly: not ``none``, not absent -- the shared view's
    fetches always send it), and the shell's secret or, on the archive
    editor's routes alone, the desktop's grant for that editor.
    """
    if grant != GRANT_AMBIENT:
        return refusal.reason if refusal else "token"
    if not isinstance(fetchSite, str) or (
            fetchSite.strip().lower() != "same-origin"):
        return "fetch_site"
    if endpoint in ARCHIVE_EDITOR_ROUTES and ArchiveEditorMatches(archiveEditor):
        return None
    if not ShellSecretMatches(secret):
        return "no_secret" if not secret else "secret"
    return None


# A Location the server may send to a request that carried SHELL_HEADER:
# printable ASCII without a backslash (Chromium reads one as a slash, and
# drops tabs and newlines, where urljoin does not).
_SHELL_REDIRECT_LOCATION = re.compile(r"[!-\[\]-~]*")
# One that names a host ("//host", "scheme://host"). With none after the
# slashes ("///api/v1/x", "http:///api/v1/x") urljoin keeps the request's
# host where Chromium reads the next segment as the host.
_SHELL_REDIRECT_AUTHORITY = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*:)?//")
_SHELL_REDIRECT_PATH = "/api/v1/"


def ShellRedirectRefusal(status, locations, requestUrl):
    """None when a response may go to a request that carried SHELL_HEADER
    (whatever its value), else why not (short, for the log; the server sends
    SHELL_REDIRECT instead).

    A redirect carries the header to its next hop, and QtWebEngine sends
    that hop before the shared view's interceptor sees it (measured on
    PySide6 6.11): the interceptor's block keeps the answer from the page,
    not the request -- and the secret -- from the next hop's server. So the
    server never sends one but to this origin's /api/v1/, where the
    interceptor would add the secret again.

    ``status`` is the response's status, ``locations`` its ``Location``
    headers, all of them (none: not a redirect), ``requestUrl`` the URL the
    request was sent to (Flask's ``request.url``: the Host it was addressed
    by). The target is the Location resolved against it; refused when there
    is more than one Location or it cannot be read the way Chromium would
    ("location"), when it is not of the request's origin ("elsewhere"), or
    when its path, decoded, is not under /api/v1/ or has a dot segment
    ("outside_api"). Origins are compared as NormalizeOrigin spells them:
    another spelling of the same IPv6 address is "elsewhere" (the safe
    side). Every 3xx with a Location is judged, 304 / 305 / 306 too, which
    Chromium does not follow: conservative on purpose.
    """
    if not 300 <= status < 400 or not locations:
        return None
    if len(locations) > 1:
        return "location"
    location = locations[0]
    if (not isinstance(location, str)
            or not _SHELL_REDIRECT_LOCATION.fullmatch(location)):
        return "location"
    try:
        if (_SHELL_REDIRECT_AUTHORITY.match(location)
                and not urlsplit(location).netloc):
            return "location"
        target = urlsplit(urljoin(requestUrl, location))
        own = urlsplit(requestUrl)
        origin = NormalizeOrigin(f"{own.scheme}://{own.netloc}")
        if origin is None or NormalizeOrigin(
                f"{target.scheme}://{target.netloc}") != origin:
            return "elsewhere"
    except ValueError:
        return "location"
    path = unquote(target.path)
    # A literal dot segment urljoin has resolved already; this catches an
    # encoded one (%2e%2e, .%2E), which Chromium resolves too.
    if (not path.startswith(_SHELL_REDIRECT_PATH) or "\\" in path
            or any(part in (".", "..") for part in path.split("/"))):
        return "outside_api"
    return None


def GrantStillValid(grant):
    """Whether a Socket.IO connection's recorded grant still holds.

    ``grant`` is what the connection was let in with: ``(GRANT_AMBIENT,
    None)`` holds for its lifetime, ``(GRANT_TOKEN, generation)`` until the
    token is regenerated. Anything else (None: the connection was refused
    writing at connect) does not hold.
    """
    if not isinstance(grant, tuple) or len(grant) != 2:
        return False
    kind, generation = grant
    if kind == GRANT_AMBIENT:
        return True
    return kind == GRANT_TOKEN and generation == _tokenGeneration


def ErrorBody(refusal):
    """The /api/v1 error envelope for a refusal (spec §2.5)."""
    return {"ok": False,
            "error": {"code": refusal.code, "message": refusal.message}}
