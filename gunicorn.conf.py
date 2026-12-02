# gunicorn settings for the squash service (read automatically from this folder)
# Listen only inside the server; Apache passes the web traffic through.
bind = "127.0.0.1:5001"
workers = 2
