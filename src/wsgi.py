"""Production WSGI entry point — run with: gunicorn wsgi:app"""

from werkzeug.middleware.proxy_fix import ProxyFix

from app.core.db import migrate_json_to_db

# One-time import of legacy JSON data files into SQLite (no-op once done)
migrate_json_to_db()

from app import create_app

app = create_app()

# Trust one proxy hop (nginx/Traefik in front) so request.scheme/host and
# url_for(_external=True) reflect the public HTTPS URL, not the container.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)
