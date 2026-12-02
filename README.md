# Squash Team Manager (Deer Park 2)

Match tracking, player fees and team kitty. Flask + SQLite, one file (`app.py`).

On the server (MiniUbuntu-Server):
- Folder: `/home/administrator/squash_app`
- Service: `squash` (gunicorn on 127.0.0.1:5001 via gunicorn.conf.py, Apache in front)
- Web address: https://squash.dyndns.org
- Database: `instance/squash.db` (not on GitHub)
- Secret key and admin PIN: `squash_private.py` (not on GitHub)
- Nightly backup: `backup_squash.py` -> `/home/administrator/squash_backups` (last 30 kept)
- Update from GitHub: `sq-update` (copy of `deploy/sq-update` in `/usr/local/bin`)
