"""The Web UI's page, the images an off-screen render holds, and the static
files (WebAccess.StaticPath()'s list alone)."""

import os

from flask import request, send_file, send_from_directory
from flask_cors import cross_origin
from loguru import logger
from werkzeug.exceptions import NotFound

from ..core import LayoutCatalog, PreviewGuard, RenderAssets, WebAccess


# Static files' MIME types by lower-case extension (no charset: werkzeug adds
# "; charset=utf-8" to text/* and text/javascript). Others are guessed.
_STATIC_MIME_TYPES = {
    ".js": "text/javascript", ".mjs": "text/javascript",
    ".css": "text/css", ".html": "text/html", ".htm": "text/html",
    ".json": "application/json", ".map": "application/json",
    ".svg": "image/svg+xml", ".png": "image/png",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".bmp": "image/bmp", ".ico": "image/x-icon",
    ".ttf": "font/ttf", ".otf": "font/otf",
    ".woff": "font/woff", ".woff2": "font/woff2",
    ".txt": "text/plain",
}


def register(app, WebServer):
    # /web/<panel> (ADR-005 S4): the desktop panels moved to React, routed by
    # the Web UI itself. Only the names in WebAccess.WEB_PANELS are pages;
    # any other is answered like a missing file -- and logged like one, as
    # file_request did for these URLs before the rule existed. /web?view=
    # designer is unchanged (a query on /web, not a panel).
    # /web/app/<panel> (ADR-005 S-final SF-5a-3) is the same page in the
    # AppShell (the navigation, the header and the footer around it): the
    # same names, one more rule of this endpoint (STATIC, like /web/<panel>).
    @app.route('/')
    @app.route('/scoreboard')
    @app.route('/team')
    @app.route('/web')
    @app.route('/web/<panel>')
    @app.route('/web/app/<panel>')
    @cross_origin()
    def web_index(panel=None):
        if panel is not None and not WebAccess.IsWebPanel(panel):
            # The URL as asked for (web/<panel> or web/app/<panel>), as
            # file_request names a refused file.
            WebServer._log_static_refusal(request.path.lstrip("/"))
            return "File not found", 404
        # Revalidated each time (ETag, 304 when unchanged): an update
        # replaces index.html in place, and a heuristically cached old one
        # points at bundles that are gone.
        response = send_file(os.path.join(LayoutCatalog.AppDirectory(),
                                          'web/build/index.html'),
                             max_age=0)
        response.cache_control.no_cache = True
        return response


    # A file an off-screen render holds for its page (ADR-007 D4,
    # core/RenderAssets: an uploaded background, the archive's frame), by
    # its id: on the preview listener alone (RENDER_ASSET), to this PC's
    # loopback alone -- the renderer's page is on 127.0.0.1, and with LAN
    # access the listener is bound to every address --, while a render
    # holds it. This server's own port, another computer, a relayed request,
    # an id no render holds and anything not an id answer like a missing
    # file. Never cached here: an id is the file's version, held only while
    # a render runs.
    @app.route('/render-asset/<asset_id>')
    def render_asset(asset_id):
        path = (WebServer._from_preview()
                and WebAccess.IsLoopback(request.remote_addr)
                and not WebAccess.IsForwarded(request.headers)
                and RenderAssets.HeldPath(asset_id))
        if not path:
            return "File not found", 404
        try:
            response = send_file(path, max_age=0)
        except OSError:
            # Gone since it was held: as missing. No path in the log.
            logger.warning("webserver: a render's held image is gone")
            return "File not found", 404
        response.cache_control.no_store = True
        return response


    # GET only (ADR-005 S3a). The route also took POST, inherited from the
    # upstream TSH fork's first commit: nothing here posts to a file, and a
    # POST only read the file back -- or answered 404 instead of 405 to a
    # POST aimed at a route that has no POST.
    @app.route('/<path:filename>')
    @cross_origin()
    def file_request(filename):
        # Only the overlays', the Web UI's and the state's files: settings,
        # the player DB and the rest of the working directory are not
        # served. A refusal answers like a missing file.
        requested = filename
        served = WebAccess.StaticPath(filename)
        if served is None:
            WebServer._log_static_refusal(filename)
            return "File not found", 404
        filename = served
        try:
            # Case-insensitive: the Windows filesystem serves
            # /Layout/Custom/... too, and it must not be cached either.
            lowered = filename.lower()
            # From a fixed table, not mimetypes: on Windows it reads the
            # registry, which an editor may have rewritten (.css as
            # text/plain: Chromium then ignores the stylesheet).
            mimetype = _STATIC_MIME_TYPES.get(os.path.splitext(lowered)[1])
            is_designer_file = lowered.startswith(
                ("layout/custom/", "layout/designer_runtime/"))
            # A template package's file (ADR-008 D7 R2): with the policy
            # that keeps its page to its origin, as the off-screen
            # renderer's filter does (the live preview has none); and not
            # cached, as a design's: the operator edits it in place.
            parts = filename.split("/")
            is_template_file = len(parts) > 2                 and parts[0].lower() == "layout"                 and LayoutCatalog.IsTemplateFolder(parts[1])
            # The shared scripts the templates and overlays load (autona.js
            # above all): an app update replaces them in place, and a page
            # that read the old one beside a new app (the live preview's
            # messages) breaks. Revalidated each time: a 304 when unchanged.
            # The kuromoji dictionary is fixed with the package, nothing
            # that mixes with an old version: the default max-age.
            is_shared_include = (
                lowered.startswith("layout/include/")
                and not lowered.startswith("layout/include/kuromoji/"))
            # The Web UI build: static/ has hashed names (immutable); the
            # other files keep their name and change with each build.
            is_build_static = lowered.startswith("web/build/static/")
            is_build_other = (
                lowered.startswith("web/build/") and not is_build_static)
            # A page for a design's preview frame gets the preview's script
            # (core/PreviewGuard): what is sent is not the file, so no 304
            # and no range of it.
            is_guarded = (WebServer._from_preview() and PreviewGuard.Wanted(
                filename, request.headers.get("Sec-Fetch-Dest")))
            # From the app's directory, the catalog's (LayoutCatalog.
            # AppDirectory), not the process's current one: an off-screen
            # render loads the page the catalog listed (ADR-007 D4).
            response = send_from_directory(
                LayoutCatalog.AppDirectory(),
                filename,
                conditional=not is_guarded,
                etag=not is_guarded,
                as_attachment=lowered.endswith('.gz'),
                mimetype=mimetype,
                max_age=31536000 if is_build_static
                else 0 if is_designer_file or is_template_file
                or is_shared_include or is_build_other else 86400
            )
            if is_template_file:
                response.headers.add("Content-Security-Policy",
                                     WebAccess.TEMPLATE_CONTENT_POLICY)
            if (is_template_file or is_shared_include or is_build_other
                    or is_designer_file):
                # Files whose name is fixed but whose content gets replaced
                # (templates, shared includes, web/build outside static/,
                # Designer output) are revalidated each time: the ETag
                # (mtime) gives a 304 when unchanged and the new version at
                # once when replaced. no-store would keep Chromium / OBS CEF
                # from storing it at all, so no 304.
                response.cache_control.no_cache = True
            if is_build_static:
                response.cache_control.immutable = True
            if is_guarded:
                response.direct_passthrough = False
                response.set_data(PreviewGuard.Add(response.get_data()))
                response.headers.pop("Last-Modified", None)
                response.headers.pop("Expires", None)
                response.headers["Cache-Control"] = "no-store"
            return response

        except NotFound:
            WebServer._log_missing_static(requested)
            return "File not found", 404
        except Exception as e:
            logger.error(f"File not found: {e}")
            return "File not found", 404
