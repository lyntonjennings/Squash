from flask import Flask, render_template_string, request, redirect, url_for, session
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from datetime import datetime

# The secret key and admin PIN live in squash_private.py on the server.
# That file is never put on GitHub (see .gitignore).
try:
    from squash_private import SECRET_KEY, ADMIN_PIN
except ImportError:
    raise SystemExit("squash_private.py is missing - it must hold SECRET_KEY and ADMIN_PIN")

app = Flask(__name__)
app.config['SECRET_KEY'] = SECRET_KEY
# The database is instance/squash.db (Flask puts it in the instance folder)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///squash.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

class Player(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    active = db.Column(db.Boolean, default=True)

class Match(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.String(50), nullable=False)
    opponent = db.Column(db.String(100), nullable=False)
    venue = db.Column(db.String(20), nullable=False)
    # The fee each player is charged for this match (each match keeps its own fee)
    fee = db.Column(db.Float, nullable=False, default=10.0)
    lineup = db.relationship('MatchPlayer', backref='match', cascade='all, delete-orphan')

class MatchPlayer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    match_id = db.Column(db.Integer, db.ForeignKey('match.id'), nullable=False)
    player_id = db.Column(db.Integer, db.ForeignKey('player.id'), nullable=False)
    # (The old 'paid' column is still in the database but no longer used:
    #  payments come only from the Receipts on the Finances page.)
    # A "freebie": the player played but is not charged for this match
    free = db.Column(db.Boolean, nullable=False, default=False)
    player = db.relationship('Player')

class Expense(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.String(50), nullable=False)
    description = db.Column(db.String(200), nullable=False)
    amount = db.Column(db.Float, nullable=False)

class Receipt(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.String(50), nullable=False)
    player_id = db.Column(db.Integer, db.ForeignKey('player.id'), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    note = db.Column(db.String(200), nullable=True)
    player = db.relationship('Player')

class Setting(db.Model):
    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.String(200), nullable=False)

# ---------------- Handicap tournament ----------------
# Scoring rules: point-a-rally to 15, must win by 2, best of 3 games.
GAME_TARGET = 15
GAMES_TO_WIN = 2

class TPlayer(db.Model):
    """A player in the handicap tournament (separate from the team squad list)."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    colour = db.Column(db.String(20), nullable=False, default='')   # key from PLAYER_COLOURS ('' = default)

# Colours a tournament player can have on the scoring screen: name -> (background, text)
PLAYER_COLOURS = {
    'blue': ('#2563eb', '#ffffff'), 'red': ('#dc2626', '#ffffff'), 'green': ('#16a34a', '#ffffff'),
    'orange': ('#ea580c', '#ffffff'), 'purple': ('#7c3aed', '#ffffff'), 'pink': ('#db2777', '#ffffff'),
    'teal': ('#0d9488', '#ffffff'), 'yellow': ('#facc15', '#111827'), 'black': ('#111827', '#ffffff'),
    'grey': ('#6b7280', '#ffffff'),
}

class TMatch(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    event = db.Column(db.String(10), nullable=False)      # 'Main' or 'Plate'
    round = db.Column(db.Integer, nullable=False)
    player_a_id = db.Column(db.Integer, db.ForeignKey('t_player.id'), nullable=False)
    player_b_id = db.Column(db.Integer, db.ForeignKey('t_player.id'), nullable=False)
    player_a = db.relationship('TPlayer', foreign_keys=[player_a_id])
    player_b = db.relationship('TPlayer', foreign_keys=[player_b_id])
    games = db.relationship('TGame', backref='match', cascade='all, delete-orphan', order_by='TGame.number')

class TGame(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    match_id = db.Column(db.Integer, db.ForeignKey('t_match.id'), nullable=False)
    number = db.Column(db.Integer, nullable=False)        # game 1, 2 or 3
    start_a = db.Column(db.Integer, nullable=False, default=0)   # handicap start
    start_b = db.Column(db.Integer, nullable=False, default=0)
    score_a = db.Column(db.Integer, nullable=False, default=0)
    score_b = db.Column(db.Integer, nullable=False, default=0)
    points = db.Column(db.String(200), nullable=False, default='')  # rally winners in order, e.g. "ABBA" (for Undo)
    typed_in = db.Column(db.Boolean, nullable=False, default=False) # score typed in afterwards, not scored live
    serve_by = db.Column(db.String(1), nullable=False, default='')   # 'A' or 'B' ('' = not set yet)
    serve_side = db.Column(db.String(1), nullable=False, default='R')  # 'R' or 'L'
    serve_log = db.Column(db.String(400), nullable=False, default='')  # serve before each rally, e.g. "ARALBR" (for Undo)

def add_column_if_missing(table, column, definition):
    """Add a new column to an existing table (the database keeps all its data)."""
    columns = [row[1] for row in db.session.execute(text(f'PRAGMA table_info("{table}")'))]
    if column in columns:
        return
    try:
        db.session.execute(text(f'ALTER TABLE "{table}" ADD COLUMN {definition}'))
        db.session.commit()
    except OperationalError:
        # Another gunicorn worker added it at the same moment - that's fine
        db.session.rollback()

def get_setting(key, default):
    s = db.session.get(Setting, key)
    return s.value if s else default

def save_setting(key, value):
    s = db.session.get(Setting, key)
    if s:
        s.value = value
    else:
        db.session.add(Setting(key=key, value=value))
    db.session.commit()

def current_match_fee():
    return parse_money(get_setting('match_fee', '10.0')) or 0.0

def parse_money(value):
    """Turn a typed amount into a number, or None if it isn't a sensible amount."""
    try:
        amount = round(float(value), 2)
    except (TypeError, ValueError):
        return None
    return amount if amount >= 0 else None

with app.app_context():
    db.create_all()
    # Database additions (safe to run every start-up)
    add_column_if_missing('match', 'fee', 'fee FLOAT NOT NULL DEFAULT 10.0')
    add_column_if_missing('match_player', 'free', 'free BOOLEAN NOT NULL DEFAULT 0')
    add_column_if_missing('t_player', 'colour', "colour VARCHAR(20) NOT NULL DEFAULT ''")
    add_column_if_missing('t_game', 'serve_by', "serve_by VARCHAR(1) NOT NULL DEFAULT ''")
    add_column_if_missing('t_game', 'serve_side', "serve_side VARCHAR(1) NOT NULL DEFAULT 'R'")
    add_column_if_missing('t_game', 'serve_log', "serve_log VARCHAR(400) NOT NULL DEFAULT ''")
    for key, default in (('opening_balance', '0.0'), ('match_fee', '10.0')):
        if not db.session.get(Setting, key):
            try:
                db.session.add(Setting(key=key, value=default))
                db.session.commit()
            except Exception:
                db.session.rollback()

# --- HTML TEMPLATE ---
TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Deer Park 2 - Squash Team Manager</title>
    <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-50 text-slate-800 min-p-6">
    <div class="max-w-7xl mx-auto p-4 sm:p-6">
        {% if active_tab != 'score' %}
        <header class="print:hidden mb-8 flex flex-col md:flex-row justify-between items-center bg-white p-6 rounded-xl shadow-sm border border-slate-200">
            <div>
                <h1 class="text-3xl font-extrabold text-emerald-700">Deer Park 2 - Squash Team Manager</h1>
                <p class="text-slate-500 text-sm mt-1">Match tracking, player fees & team kitty balance</p>
            </div>
            <div class="mt-4 md:mt-0 flex flex-wrap items-center gap-2">
                <a href="/" class="px-4 py-2 bg-slate-100 hover:bg-slate-200 rounded-lg text-sm font-medium">Dashboard</a>
                <a href="/grid" class="px-4 py-2 bg-slate-100 hover:bg-slate-200 rounded-lg text-sm font-medium">Grid View</a>
                <a href="/players" class="px-4 py-2 bg-slate-100 hover:bg-slate-200 rounded-lg text-sm font-medium">Players</a>
                <a href="/matches" class="px-4 py-2 bg-slate-100 hover:bg-slate-200 rounded-lg text-sm font-medium">Matches</a>
                <a href="/finances" class="px-4 py-2 bg-slate-100 hover:bg-slate-200 rounded-lg text-sm font-medium">Finances</a>
                <a href="/statement" class="px-4 py-2 bg-slate-100 hover:bg-slate-200 rounded-lg text-sm font-medium">Statement</a>
                <a href="/tournament" class="px-4 py-2 bg-emerald-50 hover:bg-emerald-100 text-emerald-800 rounded-lg text-sm font-medium">Tournament</a>
                
                {% if session.get('admin') %}
                    <span class="ml-2 px-3 py-1 bg-emerald-100 text-emerald-800 text-xs font-bold rounded-full">Unlocked (Admin)</span>
                    <a href="/logout" class="px-3 py-1 bg-rose-100 hover:bg-rose-200 text-rose-700 text-xs font-medium rounded-lg">Lock</a>
                {% else %}
                    <button onclick="openPinModal()" class="ml-2 px-3 py-1 bg-amber-100 hover:bg-amber-200 text-amber-800 text-xs font-semibold rounded-lg">Enter PIN</button>
                {% endif %}
            </div>
        </header>
        {% endif %}

        <!-- PIN MODAL -->
        <div id="pinModal" class="fixed inset-0 bg-black/50 hidden flex items-center justify-center z-50">
            <div class="bg-white p-6 rounded-xl shadow-xl w-full max-w-sm">
                <h3 class="text-lg font-bold mb-2">Enter Admin PIN</h3>
                <p class="text-xs text-slate-500 mb-4">Enter the 5-digit PIN to enable editing and management features.</p>
                <form method="POST" action="/login">
                    <input type="password" name="pin" placeholder="Enter PIN" required class="w-full px-3 py-2 border border-slate-300 rounded-lg mb-4 focus:outline-none focus:ring-2 focus:ring-emerald-500 text-center tracking-widest text-lg">
                    <div class="flex gap-2">
                        <button type="button" onclick="closePinModal()" class="flex-1 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 text-sm font-medium rounded-lg">Cancel</button>
                        <button type="submit" class="flex-1 py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-medium rounded-lg">Unlock</button>
                    </div>
                </form>
            </div>
        </div>

        <script>
            function openPinModal() { document.getElementById('pinModal').classList.remove('hidden'); }
            function closePinModal() { document.getElementById('pinModal').classList.add('hidden'); }
            function requirePin(event) {
                {% if not session.get('admin') %}
                    event.preventDefault();
                    openPinModal();
                {% endif %}
            }
        </script>

        {% if active_tab == 'dashboard' %}
        <!-- DASHBOARD -->
        <div class="grid grid-cols-1 md:grid-cols-3 gap-6 mb-8">
            <div class="bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                <h3 class="text-sm font-semibold text-slate-500 uppercase">Actual Bank Kitty</h3>
                <p class="text-3xl font-bold text-emerald-600 mt-2">£{{ "%.2f"|format(total_kitty) }}</p>
                <p class="text-xs text-slate-400 mt-1">Opening balance + player payments - expenses</p>
            </div>
            <div class="bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                <h3 class="text-sm font-semibold text-slate-500 uppercase">Outstanding Match Fees</h3>
                <p class="text-3xl font-bold text-amber-600 mt-2">£{{ "%.2f"|format(outstanding_fees) }}</p>
                <p class="text-xs text-slate-400 mt-1">Total owed by players who are behind</p>
                {% if total_credit > 0 %}
                <p class="text-xs text-emerald-600 font-semibold mt-1">Players in credit: £{{ "%.2f"|format(total_credit) }}</p>
                {% endif %}
            </div>
            <div class="bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                <h3 class="text-sm font-semibold text-slate-500 uppercase">Matches Played</h3>
                <p class="text-3xl font-bold text-slate-700 mt-2">{{ matches_played_count }} <span class="text-lg font-normal text-slate-400">of {{ total_matches }}</span></p>
                <p class="text-xs text-slate-400 mt-1">Matches with lineups recorded</p>
            </div>
        </div>

        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-6">
            <h2 class="text-xl font-bold mb-4">Player Payment Overview (Alphabetical)</h2>
            <div class="overflow-x-auto">
                <table class="w-full text-left border-collapse">
                    <thead>
                        <tr class="border-b border-slate-200 text-xs text-slate-500 uppercase">
                            <th class="py-3 px-4">Player Name</th>
                            <th class="py-3 px-4">Matches Played</th>
                            <th class="py-3 px-4">Fees Charged</th>
                            <th class="py-3 px-4">Paid</th>
                            <th class="py-3 px-4">Balance</th>
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100 text-sm">
                        {% for stat in player_stats %}
                        <tr>
                            <td class="py-3 px-4 font-medium">{{ stat.player.name }}</td>
                            <td class="py-3 px-4">{{ stat.matches_played }}{% if stat.freebies %} <span class="text-xs text-sky-600">({{ stat.freebies }} free)</span>{% endif %}</td>
                            <td class="py-3 px-4">£{{ "%.2f"|format(stat.total_owed) }}</td>
                            <td class="py-3 px-4 text-emerald-600">£{{ "%.2f"|format(stat.total_paid) }}</td>
                            <td class="py-3 px-4 font-semibold whitespace-nowrap">
                                {% if stat.outstanding > 0 %}
                                    <span class="text-amber-600">£{{ "%.2f"|format(stat.outstanding) }} owed</span>
                                {% elif stat.credit > 0 %}
                                    <span class="text-emerald-600">£{{ "%.2f"|format(stat.credit) }} credit</span>
                                {% else %}
                                    <span class="text-slate-400">Settled</span>
                                {% endif %}
                            </td>
                        </tr>
                        {% endfor %}
                    </tbody>
                </table>
            </div>
        </div>

        {% elif active_tab == 'grid' %}
        <!-- GRID VIEW MATRIX -->
        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-6">
            <h2 class="text-xl font-bold mb-2">Match Attendance Matrix</h2>
            <p class="text-xs text-slate-400 mb-6">✓ = played, <span class="text-sky-600 font-bold">F</span> = played as a freebie (not charged).</p>
            <div class="overflow-x-auto">
                <table class="w-auto text-left border-collapse border border-slate-200 text-sm">
                    <thead>
                        <tr class="bg-slate-50 border-b border-slate-200">
                            <th class="py-3 px-4 border-r border-slate-200 font-bold text-red-600 min-w-[180px]">Name</th>
                            {% for m in matches %}
                            <th class="py-3 px-3 border-r border-slate-200 text-center text-xs font-semibold text-red-600 whitespace-nowrap">{{ m.date }}<br><span class="text-slate-400 font-normal">vs {{ m.opponent }}</span></th>
                            {% endfor %}
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                        {% for stat in player_stats %}
                        <tr class="hover:bg-slate-50/50">
                            <td class="py-3 px-4 border-r border-slate-200 font-medium text-slate-800">{{ stat.player.name }}</td>
                            {% for m in matches %}
                            <td class="py-3 px-3 border-r border-slate-200 text-center font-bold text-emerald-600">
                                {% if m.id in stat.match_ids_free %}
                                    <span class="text-sky-600">F</span>
                                {% elif m.id in stat.match_ids_played %}
                                    ✓
                                {% else %}
                                    <span class="text-slate-200">-</span>
                                {% endif %}
                            </td>
                            {% endfor %}
                        </tr>
                        {% endfor %}
                    </tbody>
                </table>
            </div>
        </div>

        {% elif active_tab == 'players' %}
        <!-- PLAYERS MANAGEMENT -->
        <div class="grid grid-cols-1 md:grid-cols-3 gap-6">
            <div class="bg-white p-6 rounded-xl shadow-sm border border-slate-200 h-fit">
                <h2 class="text-xl font-bold mb-4">Add New Player</h2>
                <form method="POST" action="/players/add" onsubmit="requirePin(event)" class="space-y-4">
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Player Name</label>
                        <input type="text" name="name" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <button type="submit" class="w-full py-2 bg-emerald-600 hover:bg-emerald-700 text-white font-medium rounded-lg">Add Player</button>
                </form>
            </div>
            <div class="md:col-span-2 bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                <h2 class="text-xl font-bold mb-4">Squad List (Alphabetical)</h2>
                <div class="overflow-x-auto">
                    <table class="w-full text-left border-collapse">
                        <thead>
                            <tr class="border-b border-slate-200 text-xs text-slate-500 uppercase">
                                <th class="py-3 px-4">Name</th>
                                <th class="py-3 px-4">Status</th>
                                <th class="py-3 px-4 text-right">Actions</th>
                            </tr>
                        </thead>
                        <tbody class="divide-y divide-slate-100 text-sm">
                            {% for player in players %}
                            <tr>
                                <td class="py-3 px-4 font-medium">{{ player.name }}</td>
                                <td class="py-3 px-4">
                                    <span class="px-2 py-1 text-xs rounded-full {% if player.active %}bg-emerald-100 text-emerald-700{% else %}bg-slate-100 text-slate-500{% endif %}">
                                        {{ 'Active' if player.active else 'Inactive' }}
                                    </span>
                                </td>
                                <td class="py-3 px-4 text-right">
                                    <a href="/players/toggle/{{ player.id }}" onclick="requirePin(event)" class="text-xs text-slate-600 hover:text-emerald-600 font-medium">Toggle Status</a>
                                </td>
                            </tr>
                            {% endfor %}
                        </tbody>
                    </table>
                </div>
            </div>
        </div>

        {% elif active_tab == 'matches' %}
        <!-- MATCHES MANAGEMENT -->
        <div class="grid grid-cols-1 md:grid-cols-3 gap-6 mb-8">
            <div class="bg-white p-6 rounded-xl shadow-sm border border-slate-200 h-fit">
                <h2 class="text-xl font-bold mb-4">Schedule Match</h2>
                <form method="POST" action="/matches/add" onsubmit="requirePin(event)" class="space-y-4">
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Date</label>
                        <input type="date" name="date" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Opponent</label>
                        <input type="text" name="opponent" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Venue</label>
                        <select name="venue" class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                            <option value="Home">Home</option>
                            <option value="Away">Away</option>
                        </select>
                    </div>
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Fee per player (£)</label>
                        <input type="number" step="0.01" min="0" name="fee" value="{{ '%.2f'|format(match_fee) }}" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                        <p class="text-xs text-slate-400 mt-1">Filled in from the current match fee (set on the Finances page).</p>
                    </div>
                    <button type="submit" class="w-full py-2 bg-emerald-600 hover:bg-emerald-700 text-white font-medium rounded-lg">Create Match</button>
                </form>
            </div>
            <div class="md:col-span-2 bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                <h2 class="text-xl font-bold mb-4">Matches & Lineups</h2>
                <div class="space-y-6">
                    {% for m in matches %}
                    <div id="match-{{ m.id }}" class="border border-slate-200 rounded-lg p-4 scroll-mt-4">
                        <div class="flex flex-wrap justify-between items-center gap-2 mb-3">
                            <div>
                                <span class="font-bold text-slate-800">{{ m.date }} vs {{ m.opponent }}</span>
                                <span class="ml-2 px-2 py-0.5 text-xs rounded bg-slate-100 font-medium">{{ m.venue }}</span>
                                <span class="ml-1 px-2 py-0.5 text-xs rounded bg-emerald-50 text-emerald-700 font-medium">£{{ "%.2f"|format(m.fee) }} each</span>
                            </div>
                            <a href="/matches/delete/{{ m.id }}" onclick="if (!confirm('Delete this match and its lineup?')) { event.preventDefault(); return; } requirePin(event)" class="text-xs text-rose-500 hover:underline">Delete Match</a>
                        </div>
                        <details class="mb-3">
                            <summary class="text-xs text-slate-600 hover:text-emerald-600 font-medium cursor-pointer">Edit match details</summary>
                            <form method="POST" action="/matches/edit/{{ m.id }}" onsubmit="requirePin(event)" class="mt-2 grid grid-cols-2 sm:grid-cols-4 gap-2 items-end">
                                <div>
                                    <label class="block text-xs text-slate-500 mb-1">Date</label>
                                    <input type="date" name="date" value="{{ m.date }}" required class="w-full text-sm px-2 py-1 border border-slate-300 rounded-lg">
                                </div>
                                <div>
                                    <label class="block text-xs text-slate-500 mb-1">Opponent</label>
                                    <input type="text" name="opponent" value="{{ m.opponent }}" required class="w-full text-sm px-2 py-1 border border-slate-300 rounded-lg">
                                </div>
                                <div>
                                    <label class="block text-xs text-slate-500 mb-1">Venue</label>
                                    <select name="venue" class="w-full text-sm px-2 py-1 border border-slate-300 rounded-lg">
                                        <option value="Home" {% if m.venue == 'Home' %}selected{% endif %}>Home</option>
                                        <option value="Away" {% if m.venue == 'Away' %}selected{% endif %}>Away</option>
                                    </select>
                                </div>
                                <div>
                                    <label class="block text-xs text-slate-500 mb-1">Fee (£)</label>
                                    <input type="number" step="0.01" min="0" name="fee" value="{{ '%.2f'|format(m.fee) }}" required class="w-full text-sm px-2 py-1 border border-slate-300 rounded-lg">
                                </div>
                                <button type="submit" class="col-span-2 sm:col-span-4 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium rounded-lg">Save changes</button>
                            </form>
                        </details>
                        <div class="mb-3 text-xs text-slate-500">
                            Players played ({{ m.lineup|length }}):
                            {% for mp in m.lineup|sort(attribute='player.name') %}
                                <span class="inline-flex items-center gap-1 {% if mp.free %}bg-sky-50 text-sky-800{% else %}bg-slate-100{% endif %} px-2 py-1 rounded ml-1 mb-1">
                                    {{ mp.player.name }}{% if mp.free %} <span class="font-semibold">(freebie)</span>{% endif %}
                                </span>
                            {% else %}
                                <span class="italic">No players picked yet.</span>
                            {% endfor %}
                        </div>
                        {% set in_lineup = {} %}
                        {% for mp in m.lineup %}{% set _ = in_lineup.update({mp.player_id: mp.free}) %}{% endfor %}
                        <details>
                            <summary class="text-xs text-slate-600 hover:text-emerald-600 font-medium cursor-pointer">Pick players</summary>
                            <form method="POST" action="/matches/lineup/{{ m.id }}" onsubmit="requirePin(event)" class="mt-2">
                                <div class="grid grid-cols-1 sm:grid-cols-2 gap-x-6">
                                    <div class="flex justify-between text-xs text-slate-400 uppercase px-2 py-1"><span>Player</span><span>Played &nbsp; Freebie</span></div>
                                    <div class="hidden sm:flex justify-between text-xs text-slate-400 uppercase px-2 py-1"><span>Player</span><span>Played &nbsp; Freebie</span></div>
                                    {% for player in players %}
                                    {% if player.active or player.id in in_lineup %}
                                    <div class="flex items-center justify-between border-b border-slate-100 px-2 py-2 text-sm">
                                        <span>{{ player.name }}{% if not player.active %} <span class="text-xs text-slate-400">(inactive)</span>{% endif %}</span>
                                        <span class="flex items-center gap-8 pr-3">
                                            <input type="checkbox" name="played" value="{{ player.id }}" id="p{{ m.id }}_{{ player.id }}"
                                                   {% if player.id in in_lineup %}checked{% endif %}
                                                   onchange="if (!this.checked) document.getElementById('f{{ m.id }}_{{ player.id }}').checked = false"
                                                   class="w-5 h-5 accent-emerald-600">
                                            <input type="checkbox" name="free" value="{{ player.id }}" id="f{{ m.id }}_{{ player.id }}"
                                                   {% if in_lineup.get(player.id) %}checked{% endif %}
                                                   onchange="if (this.checked) document.getElementById('p{{ m.id }}_{{ player.id }}').checked = true"
                                                   class="w-5 h-5 accent-sky-600">
                                        </span>
                                    </div>
                                    {% endif %}
                                    {% endfor %}
                                </div>
                                <button type="submit" class="mt-3 w-full sm:w-auto px-6 py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-medium rounded-lg">Save players</button>
                            </form>
                        </details>
                    </div>
                    {% endfor %}
                </div>
            </div>
        </div>

        {% elif active_tab == 'tournament' %}
        <!-- HANDICAP TOURNAMENT -->
        {% macro leaderboard(table, show_out) %}
        <div class="overflow-x-auto">
            <table class="w-full text-left border-collapse text-sm">
                <thead>
                    <tr class="border-b border-slate-200 text-xs text-slate-500 uppercase">
                        <th class="py-2 px-2">Player</th>
                        <th class="py-2 px-2 text-center">Matches</th>
                        <th class="py-2 px-2 text-center">Won</th>
                        <th class="py-2 px-2 text-center">Lost</th>
                        <th class="py-2 px-2 text-center">Games played</th>
                        <th class="py-2 px-2 text-center">Games W-L</th>
                        <th class="py-2 px-2 text-center">Points +/-</th>
                    </tr>
                </thead>
                <tbody class="divide-y divide-slate-100">
                    {% for row in table %}
                    <tr>
                        <td class="py-2 px-2 font-medium whitespace-nowrap">{{ row.name }}{% if show_out and row.out %} <span class="text-xs text-slate-400">(out)</span>{% endif %}</td>
                        <td class="py-2 px-2 text-center">{{ row.played }}</td>
                        <td class="py-2 px-2 text-center font-semibold text-emerald-700">{{ row.won }}</td>
                        <td class="py-2 px-2 text-center">{{ row.lost }}</td>
                        <td class="py-2 px-2 text-center">{{ row.games_played }}</td>
                        <td class="py-2 px-2 text-center whitespace-nowrap">{{ row.games_for }}-{{ row.games_against }}</td>
                        <td class="py-2 px-2 text-center">{{ '%+d'|format(row.points_diff) }}</td>
                    </tr>
                    {% endfor %}
                </tbody>
            </table>
        </div>
        {% endmacro %}
        <div class="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <div class="lg:col-span-2 space-y-6">
                {% if standings['Overall'] %}
                <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-4 sm:p-6">
                    <h2 class="text-xl font-bold mb-1">Overall Leaderboard</h2>
                    <p class="text-xs text-slate-400 mb-4">All finished matches, Main and Plate together. Games played counts every completed game.</p>
                    {{ leaderboard(standings['Overall'], false) }}
                </div>
                {% endif %}
                {% for ev in ['Main', 'Plate'] %}
                <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-4 sm:p-6">
                    <h2 class="text-xl font-bold mb-1">{{ ev }} Event</h2>
                    <p class="text-xs text-slate-400 mb-4">PAR to {{ game_target }}, win by 2, best of 3 games.</p>
                    {% if standings[ev] %}
                    <h3 class="text-sm font-semibold text-slate-500 uppercase mb-2">{{ ev }} Leaderboard</h3>
                    <div class="mb-6">{{ leaderboard(standings[ev], true) }}</div>
                    {% endif %}

                    {% for rnd, rmatches in rounds[ev] %}
                    <h3 class="text-sm font-semibold text-slate-500 uppercase mb-2 mt-4">Round {{ rnd }}</h3>
                    <div class="space-y-2">
                        {% for info in rmatches %}
                        {% set tm = info.match %}
                        <div class="border border-slate-200 rounded-lg p-3 flex flex-wrap items-center justify-between gap-2">
                            <div class="text-sm">
                                <span class="inline-block w-2.5 h-2.5 rounded-full" style="background: {{ pcol(tm.player_a, 'A')[0] }}"></span>
                                <span class="{% if info.winner == 'A' %}font-bold text-emerald-700{% endif %}">{{ tm.player_a.name }}</span>
                                <span class="text-slate-400">v</span>
                                <span class="inline-block w-2.5 h-2.5 rounded-full" style="background: {{ pcol(tm.player_b, 'B')[0] }}"></span>
                                <span class="{% if info.winner == 'B' %}font-bold text-emerald-700{% endif %}">{{ tm.player_b.name }}</span>
                                <div class="text-xs text-slate-500 mt-1">
                                    {% for g in tm.games %}
                                        <span class="mr-2 {% if not info.game_winners[loop.index0] %}text-amber-600 font-semibold{% endif %}">{{ g.score_a }}-{{ g.score_b }}</span>
                                    {% else %}
                                        <span class="italic">Not started</span>
                                    {% endfor %}
                                </div>
                            </div>
                            <div class="flex items-center gap-2">
                                {% if info.winner %}
                                    <span class="px-2 py-0.5 text-xs rounded bg-emerald-50 text-emerald-700 font-medium">Finished</span>
                                {% elif tm.games %}
                                    <span class="px-2 py-0.5 text-xs rounded bg-amber-50 text-amber-700 font-medium">In play</span>
                                {% endif %}
                                {% if tm.games %}<a href="/tournament/scorecard/{{ tm.id }}" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-xs font-medium rounded-lg">Card</a>{% endif %}
                                <a href="/tournament/score/{{ tm.id }}" class="px-3 py-1.5 bg-slate-800 hover:bg-slate-900 text-white text-xs font-medium rounded-lg">{{ 'View' if info.winner else 'Score' }}</a>
                            </div>
                        </div>
                        {% endfor %}
                    </div>
                    {% else %}
                    <p class="text-sm italic text-slate-400">No {{ ev }} matches yet.</p>
                    {% endfor %}
                </div>
                {% endfor %}
            </div>

            <div class="space-y-6">
                <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-4 sm:p-6">
                    <h2 class="text-lg font-bold mb-4">Add Match</h2>
                    {% if tplayers|length < 2 %}
                    <p class="text-sm text-slate-500">Add at least two tournament players first (below).</p>
                    {% else %}
                    <form method="POST" action="/tournament/matches/add" onsubmit="requirePin(event)" class="space-y-3">
                        <div class="grid grid-cols-2 gap-2">
                            <div>
                                <label class="block text-xs text-slate-500 mb-1">Event</label>
                                <select name="event" class="w-full text-sm px-2 py-2 border border-slate-300 rounded-lg">
                                    <option value="Main">Main</option>
                                    <option value="Plate">Plate</option>
                                </select>
                            </div>
                            <div>
                                <label class="block text-xs text-slate-500 mb-1">Round</label>
                                <input type="number" name="round" min="1" value="{{ next_round }}" required class="w-full text-sm px-2 py-2 border border-slate-300 rounded-lg">
                            </div>
                        </div>
                        <div>
                            <label class="block text-xs text-slate-500 mb-1">Player</label>
                            <select name="player_a" class="w-full text-sm px-2 py-2 border border-slate-300 rounded-lg">
                                {% for tp in tplayers %}<option value="{{ tp.id }}">{{ tp.name }}</option>{% endfor %}
                            </select>
                        </div>
                        <div>
                            <label class="block text-xs text-slate-500 mb-1">plays</label>
                            <select name="player_b" class="w-full text-sm px-2 py-2 border border-slate-300 rounded-lg">
                                {% for tp in tplayers %}<option value="{{ tp.id }}" {% if loop.index == 2 %}selected{% endif %}>{{ tp.name }}</option>{% endfor %}
                            </select>
                        </div>
                        <details class="border border-slate-200 rounded-lg p-2">
                            <summary class="text-sm font-medium text-slate-700 cursor-pointer">Already played? Enter the game scores</summary>
                            <p class="text-xs text-slate-500 mt-2 mb-2">Final score of each game: first player's score on the left. Leave game 3 empty if it wasn't needed.</p>
                            {% for n in [1, 2, 3] %}
                            <div class="grid grid-cols-[auto_1fr_auto_1fr] items-center gap-2 mb-2">
                                <span class="text-xs text-slate-500 w-12">Game {{ n }}</span>
                                <input type="text" inputmode="text" autocomplete="off" name="ga{{ n }}" class="w-full text-center text-sm px-2 py-2 border border-slate-300 rounded-lg">
                                <span class="text-slate-400">-</span>
                                <input type="text" inputmode="text" autocomplete="off" name="gb{{ n }}" class="w-full text-center text-sm px-2 py-2 border border-slate-300 rounded-lg">
                            </div>
                            {% endfor %}
                        </details>
                        <button type="submit" class="w-full py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-medium rounded-lg">Add Match</button>
                    </form>
                    {% endif %}
                    {% if message %}<p class="text-sm text-rose-600 mt-3">{{ message }}</p>{% endif %}
                </div>

                <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-4 sm:p-6">
                    <h2 class="text-lg font-bold mb-4">Tournament Players ({{ tplayers|length }})</h2>
                    <form method="POST" action="/tournament/players/add" onsubmit="requirePin(event)" class="flex gap-2 mb-4">
                        <input type="text" name="name" required placeholder="Player name" class="flex-1 text-sm px-2 py-2 border border-slate-300 rounded-lg">
                        <button type="submit" class="px-3 py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium rounded-lg">Add</button>
                    </form>
                    {% if squad_not_added %}
                    <form method="POST" action="/tournament/players/add_squad" onsubmit="requirePin(event)" class="mb-4">
                        <button type="submit" class="w-full py-1.5 bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs font-medium rounded-lg">Add all {{ squad_not_added }} active squad players</button>
                    </form>
                    {% endif %}
                    <div class="divide-y divide-slate-100">
                        {% for tp in tplayers %}
                        <details class="py-2">
                            <summary class="text-sm cursor-pointer">{% if tp.colour %}<span class="inline-block w-3 h-3 rounded-full align-middle mr-1" style="background: {{ pcol(tp)[0] }}"></span>{% endif %}{{ tp.name }}</summary>
                            <form method="POST" action="/tournament/players/colour/{{ tp.id }}" onsubmit="requirePin(event)" class="flex flex-wrap items-center gap-1.5 mt-2">
                                <span class="text-xs text-slate-500 mr-1">Colour:</span>
                                {% for key, cols in player_colours.items() %}
                                <button type="submit" name="colour" value="{{ key }}" title="{{ key }}" class="w-7 h-7 rounded-full {% if tp.colour == key %}ring-2 ring-offset-2 ring-slate-800{% endif %}" style="background: {{ cols[0] }}"></button>
                                {% endfor %}
                                {% if tp.colour %}<button type="submit" name="colour" value="" class="text-xs text-slate-500 underline ml-1">none</button>{% endif %}
                            </form>
                            <form method="POST" action="/tournament/players/rename/{{ tp.id }}" onsubmit="requirePin(event)" class="flex gap-2 mt-2">
                                <input type="text" name="name" value="{{ tp.name }}" required class="flex-1 text-sm px-2 py-1 border border-slate-300 rounded-lg">
                                <button type="submit" class="px-3 py-1 bg-slate-800 text-white text-xs font-medium rounded-lg">Rename</button>
                            </form>
                            {% if tp.id not in used_player_ids %}
                            <form method="POST" action="/tournament/players/delete/{{ tp.id }}" onsubmit="if (!confirm('Remove {{ tp.name }}?')) { event.preventDefault(); return; } requirePin(event)" class="mt-1">
                                <button type="submit" class="text-xs text-rose-500 hover:underline">Remove player</button>
                            </form>
                            {% endif %}
                        </details>
                        {% else %}
                        <p class="text-sm italic text-slate-400">No players yet.</p>
                        {% endfor %}
                    </div>
                </div>
            </div>
        </div>

        {% elif active_tab == 'score' %}
        <!-- SCORING SCREEN (phone first) -->
        {% set tm = info.match %}
        {% set g = info.current %}
        {% set last = info.last %}
        <div class="max-w-xl mx-auto">
            <div class="flex items-center justify-between mb-3">
                <a href="/tournament" class="text-sm text-slate-600 hover:text-emerald-700">&larr; Tournament</a>
                <span class="text-xs text-slate-500">{{ tm.event }} &middot; Round {{ tm.round }} &middot; <a href="/tournament/scorecard/{{ tm.id }}" class="underline hover:text-emerald-700">Score card</a></span>
                {% if session.get('admin') %}
                    <span class="px-2 py-0.5 bg-emerald-100 text-emerald-800 text-xs font-bold rounded-full">Ref</span>
                {% else %}
                    <button onclick="openPinModal()" class="px-2 py-1 bg-amber-100 text-amber-800 text-xs font-semibold rounded-lg">PIN to score</button>
                {% endif %}
            </div>

            <!-- games so far -->
            <div class="bg-white rounded-xl border border-slate-200 p-3 mb-3 text-sm">
                <div class="grid grid-cols-[1fr_auto_auto_auto] gap-x-4 gap-y-1 items-center">
                    <span></span>
                    {% for n in range(1, 4) %}<span class="text-xs text-slate-400 text-center">G{{ n }}</span>{% endfor %}
                    {% for side, player in [('A', tm.player_a), ('B', tm.player_b)] %}
                        <span class="font-semibold truncate flex items-center gap-1.5"><span class="inline-block w-3 h-3 rounded-full shrink-0" style="background: {{ pcol(player, side)[0] }}"></span>{{ player.name }}{% if info.winner == side %} &#10003;{% endif %}</span>
                        {% for n in range(3) %}
                            {% if n < tm.games|length %}
                                {% set gg = tm.games[n] %}
                                <span class="text-center tabular-nums {% if info.game_winners[n] == side %}font-bold text-emerald-700{% endif %}">{{ gg.score_a if side == 'A' else gg.score_b }}</span>
                            {% else %}
                                <span class="text-center text-slate-300">-</span>
                            {% endif %}
                        {% endfor %}
                    {% endfor %}
                </div>
            </div>

            {% if message %}<p class="text-sm text-rose-600 mb-3 text-center">{{ message }}</p>{% endif %}

            {% if g %}
            <!-- live game -->
            <div class="text-center text-xs text-slate-500 mb-2">Game {{ g.number }} &middot; started {{ g.start_a }} / {{ g.start_b }}</div>
            <div class="grid grid-cols-2 gap-3">
                {% for side, player, score in [('A', tm.player_a, g.score_a), ('B', tm.player_b, g.score_b)] %}
                {% set c = pcol(player, side) %}
                <div class="bg-white rounded-xl border border-slate-200 p-3 text-center" style="border-top: 10px solid {{ c[0] }}">
                    <div class="font-bold truncate" style="color: {{ c[0] if c[0] != '#facc15' else '#111827' }}">{{ player.name }}</div>
                    {% if g.serve_by == side %}
                    <div class="mt-1 py-1 rounded-lg bg-amber-400 text-slate-900 text-sm font-extrabold tracking-wide">SERVING &middot; {{ 'RIGHT' if g.serve_side == 'R' else 'LEFT' }}</div>
                    {% else %}
                    <div class="mt-1 py-1 text-sm">&nbsp;</div>
                    {% endif %}
                    <div class="text-7xl font-extrabold tabular-nums my-2 {% if score < 0 %}text-rose-600{% endif %}">{{ score }}</div>
                    {% if session.get('admin') %}
                    <form method="POST" action="/tournament/score/{{ tm.id }}/point" onsubmit="this.querySelector('button').disabled = true">
                        <input type="hidden" name="side" value="{{ side }}">
                        <input type="hidden" name="expect" value="{{ g.points|length }}">
                        <button type="submit" class="w-full h-28 active:opacity-70 text-4xl font-bold rounded-xl" style="background: {{ c[0] }}; color: {{ c[1] }}">+1</button>
                    </form>
                    {% endif %}
                </div>
                {% endfor %}
            </div>
            {% if info.game_point %}<p class="text-center text-sm font-semibold text-amber-600 mt-3">{{ info.game_point }}</p>{% endif %}
            {% if session.get('admin') %}
                {% if g.serve_by in ['A', 'B'] %}
                <form method="POST" action="/tournament/score/{{ tm.id }}/serve" class="text-center mt-3">
                    <input type="hidden" name="serve_by" value="{{ g.serve_by }}">
                    <input type="hidden" name="serve_side" value="{{ 'L' if g.serve_side == 'R' else 'R' }}">
                    <button type="submit" class="px-4 py-2 bg-amber-100 hover:bg-amber-200 text-amber-900 text-sm font-semibold rounded-lg">Swap side (serve from the {{ 'left' if g.serve_side == 'R' else 'right' }})</button>
                </form>
                <details class="text-center mt-2">
                    <summary class="text-xs text-slate-500 cursor-pointer">Wrong server?</summary>
                    <div class="flex justify-center gap-2 mt-2">
                        {% for side, player in [('A', tm.player_a), ('B', tm.player_b)] %}
                        <form method="POST" action="/tournament/score/{{ tm.id }}/serve">
                            <input type="hidden" name="serve_by" value="{{ side }}">
                            <input type="hidden" name="serve_side" value="R">
                            <button type="submit" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-xs font-medium rounded-lg">{{ player.name }} serves (right)</button>
                        </form>
                        {% endfor %}
                    </div>
                </details>
                {% else %}
                <div class="bg-amber-50 border border-amber-200 rounded-xl p-3 mt-3 text-center">
                    <p class="text-sm font-semibold text-amber-900 mb-2">Who is serving now?</p>
                    <div class="flex justify-center gap-2">
                        {% for side, player in [('A', tm.player_a), ('B', tm.player_b)] %}
                        <form method="POST" action="/tournament/score/{{ tm.id }}/serve">
                            <input type="hidden" name="serve_by" value="{{ side }}">
                            <input type="hidden" name="serve_side" value="R">
                            <button type="submit" class="px-4 py-2 bg-amber-400 hover:bg-amber-500 text-slate-900 text-sm font-bold rounded-lg">{{ player.name }}</button>
                        </form>
                        {% endfor %}
                    </div>
                    <p class="text-xs text-amber-800 mt-2">They start on the right; use Swap side if not.</p>
                </div>
                {% endif %}
            {% endif %}
            {% elif info.winner %}
            <div class="bg-emerald-50 border border-emerald-200 rounded-xl p-6 text-center">
                <div class="text-sm text-emerald-700">Match won by</div>
                <div class="text-3xl font-extrabold text-emerald-800">{{ tm.player_a.name if info.winner == 'A' else tm.player_b.name }}</div>
                <div class="text-sm text-emerald-700 mt-1">{{ info.games_a }}-{{ info.games_b }} in games</div>
            </div>
            {% elif session.get('admin') %}
            <!-- set up the next game -->
            <div class="bg-white rounded-xl border border-slate-200 p-4">
                <h3 class="font-bold mb-1">Game {{ info.next_number }}: starting handicap</h3>
                <p class="text-xs text-slate-500 mb-3">Each player's starting score, e.g. -5 and 3. Use the buttons: &plusmn; turns a number minus (or back).</p>
                <script>
                    function hcap(id, step) {
                        var box = document.getElementById(id);
                        var n = parseInt(String(box.value).replace(/[\u2212\u2013]/g, '-'), 10) || 0;
                        box.value = step === 0 ? -n : n + step;
                    }
                </script>
                <form method="POST" action="/tournament/score/{{ tm.id }}/start" class="space-y-3">
                    <div class="grid grid-cols-2 gap-3">
                        <div>
                            <label class="block text-sm font-medium truncate mb-1">{{ tm.player_a.name }}</label>
                            <input type="text" id="start_a" name="start_a" value="{{ info.default_a }}" required inputmode="numeric" autocomplete="off" class="w-full text-2xl text-center px-2 py-2 border border-slate-300 rounded-lg">
                            <div class="grid grid-cols-3 gap-1 mt-1">
                                <button type="button" onclick="hcap('start_a', -1)" class="py-2 bg-slate-100 active:bg-slate-300 rounded-lg font-bold">&minus;1</button>
                                <button type="button" onclick="hcap('start_a', 0)" class="py-2 bg-slate-100 active:bg-slate-300 rounded-lg font-bold">&plusmn;</button>
                                <button type="button" onclick="hcap('start_a', 1)" class="py-2 bg-slate-100 active:bg-slate-300 rounded-lg font-bold">+1</button>
                            </div>
                        </div>
                        <div>
                            <label class="block text-sm font-medium truncate mb-1">{{ tm.player_b.name }}</label>
                            <input type="text" id="start_b" name="start_b" value="{{ info.default_b }}" required inputmode="numeric" autocomplete="off" class="w-full text-2xl text-center px-2 py-2 border border-slate-300 rounded-lg">
                            <div class="grid grid-cols-3 gap-1 mt-1">
                                <button type="button" onclick="hcap('start_b', -1)" class="py-2 bg-slate-100 active:bg-slate-300 rounded-lg font-bold">&minus;1</button>
                                <button type="button" onclick="hcap('start_b', 0)" class="py-2 bg-slate-100 active:bg-slate-300 rounded-lg font-bold">&plusmn;</button>
                                <button type="button" onclick="hcap('start_b', 1)" class="py-2 bg-slate-100 active:bg-slate-300 rounded-lg font-bold">+1</button>
                            </div>
                        </div>
                    </div>
                    <div>
                        <p class="text-sm font-medium mb-1">Serves first{% if info.next_number > 1 %} <span class="text-xs text-slate-400">(winner of the last game)</span>{% endif %}</p>
                        <div class="grid grid-cols-2 gap-3">
                            {% for side, player in [('A', tm.player_a), ('B', tm.player_b)] %}
                            <label class="flex items-center gap-2 border border-slate-300 rounded-lg px-3 py-2 text-sm">
                                <input type="radio" name="serve_by" value="{{ side }}" {% if info.default_server == side %}checked{% endif %} class="w-5 h-5 accent-amber-500">
                                <span class="truncate">{{ player.name }}</span>
                            </label>
                            {% endfor %}
                        </div>
                    </div>
                    <button type="submit" class="w-full py-3 bg-emerald-600 hover:bg-emerald-700 text-white font-semibold rounded-xl">Start Game {{ info.next_number }}</button>
                </form>
                <details class="mt-4">
                    <summary class="text-xs text-slate-600 cursor-pointer">Game already played? Type in the final score</summary>
                    <form method="POST" action="/tournament/score/{{ tm.id }}/typed" class="mt-2 space-y-2">
                        <div class="grid grid-cols-2 gap-3">
                            <input type="text" inputmode="text" autocomplete="off" name="score_a" required placeholder="{{ tm.player_a.name }}" class="w-full text-center px-2 py-2 border border-slate-300 rounded-lg">
                            <input type="text" inputmode="text" autocomplete="off" name="score_b" required placeholder="{{ tm.player_b.name }}" class="w-full text-center px-2 py-2 border border-slate-300 rounded-lg">
                        </div>
                        <button type="submit" class="w-full py-2 bg-slate-800 text-white text-sm font-medium rounded-lg">Save Game {{ info.next_number }} score</button>
                    </form>
                </details>
            </div>
            {% else %}
            <p class="text-center text-sm text-slate-500">Waiting for the next game to start.</p>
            {% endif %}

            {% if session.get('admin') and last %}
            <div class="flex justify-center gap-3 mt-4">
                {% if last.points %}
                <form method="POST" action="/tournament/score/{{ tm.id }}/undo" onsubmit="this.querySelector('button').disabled = true">
                    <input type="hidden" name="expect" value="{{ last.points|length }}">
                    <button type="submit" class="px-6 py-3 bg-slate-200 hover:bg-slate-300 text-slate-800 font-semibold rounded-xl">&#8630; Undo last point</button>
                </form>
                {% else %}
                <form method="POST" action="/tournament/score/{{ tm.id }}/remove_game" onsubmit="if (!confirm('Remove game {{ last.number }}?')) event.preventDefault()">
                    <button type="submit" class="px-4 py-3 bg-slate-100 hover:bg-slate-200 text-slate-700 text-sm font-medium rounded-xl">Remove game {{ last.number }} (to change its handicap or score)</button>
                </form>
                {% endif %}
            </div>
            {% endif %}

            {% if session.get('admin') and not tm.games %}
            <form method="POST" action="/tournament/matches/delete/{{ tm.id }}" onsubmit="if (!confirm('Delete this match?')) event.preventDefault()" class="text-center mt-8">
                <button type="submit" class="text-xs text-rose-500 hover:underline">Delete this match (added by mistake)</button>
            </form>
            {% endif %}
        </div>
        {% if not session.get('admin') and not info.winner %}
        <script>setTimeout(function () { location.reload(); }, 10000);</script>
        {% endif %}

        {% elif active_tab == 'scorecard' %}
        <!-- TRADITIONAL SCORE CARD -->
        {% set tm = info.match %}
        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-4 sm:p-6 print:shadow-none print:border-0 print:p-0">
            <div class="flex flex-wrap items-start justify-between gap-2 mb-4">
                <div>
                    <a href="/tournament/score/{{ tm.id }}" class="print:hidden text-sm text-slate-600 hover:text-emerald-700">&larr; Back to scoring</a>
                    <h2 class="text-xl font-bold mt-1">Score card</h2>
                    <p class="text-sm text-slate-600">{{ tm.event }} event &middot; Round {{ tm.round }} &middot; PAR to {{ 15 }}, best of 3</p>
                    <p class="text-sm mt-1">
                        <span style="color: {{ pcol(tm.player_a, 'A')[0] }}" class="font-bold">{{ tm.player_a.name }}</span> v
                        <span style="color: {{ pcol(tm.player_b, 'B')[0] }}" class="font-bold">{{ tm.player_b.name }}</span>
                        {% if info.winner %}&middot; won by <b>{{ tm.player_a.name if info.winner == 'A' else tm.player_b.name }}</b> {{ info.games_a }}-{{ info.games_b }}{% endif %}
                    </p>
                </div>
                <button type="button" onclick="window.print()" class="print:hidden px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium rounded-lg">Print</button>
            </div>
            <p class="text-xs text-slate-500 mb-4">Each column is a rally. The server's score is written with the box they served from (R or L); <b>/</b> marks a hand-out. First column = starting handicap.</p>
            {% for card in cards %}
            {% set g = card.game %}
            <div class="mb-6">
                <h3 class="font-bold text-sm mb-1">Game {{ g.number }}
                    <span class="font-normal text-slate-500">&middot; {{ g.score_a }}-{{ g.score_b }}
                    {% if card.winner %}&middot; to {{ tm.player_a.name if card.winner == 'A' else tm.player_b.name }}{% else %}&middot; in play{% endif %}</span></h3>
                {% if g.typed_in %}
                <p class="text-sm text-slate-500 italic">Final score typed in afterwards ({{ g.score_a }}-{{ g.score_b }}), so there is no rally-by-rally record.</p>
                {% else %}
                <div class="overflow-x-auto">
                    <table class="border-collapse text-xs font-mono">
                        {% for side, player in [('A', tm.player_a), ('B', tm.player_b)] %}
                        <tr>
                            <th class="sticky left-0 bg-white border border-slate-300 px-2 py-1.5 text-left font-sans font-semibold whitespace-nowrap" style="border-left: 6px solid {{ pcol(player, side)[0] }}">{{ player.name }}</th>
                            {% for col in card.columns %}
                            <td class="border border-slate-300 px-1.5 py-1.5 text-center whitespace-nowrap min-w-[2.6rem]
                                {% if col.kind == 'start' %}bg-slate-100 text-slate-600{% elif col.kind == 'end' %}bg-emerald-50 font-bold{% endif %}">{{ col[side] }}</td>
                            {% endfor %}
                        </tr>
                        {% endfor %}
                    </table>
                </div>
                {% endif %}
            </div>
            {% else %}
            <p class="text-sm italic text-slate-400">No games yet.</p>
            {% endfor %}
        </div>

        {% elif active_tab == 'statement' %}
        <!-- KITTY STATEMENT -->
        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-4 sm:p-6 print:shadow-none print:border-0 print:p-0">
            <div class="flex flex-col sm:flex-row sm:items-end justify-between gap-4 mb-6">
                <div>
                    <h2 class="text-xl font-bold">Kitty Statement</h2>
                    <p class="text-sm text-slate-500">Deer Park 2 squash team &middot;
                        {% if date_from or date_to %}{{ date_from|uk_date if date_from else 'Start' }} to {{ date_to|uk_date if date_to else 'today' }}{% else %}All entries{% endif %}</p>
                </div>
                <form method="GET" action="/statement" class="print:hidden flex flex-wrap items-end gap-2">
                    <div>
                        <label class="block text-xs text-slate-500 mb-1">From</label>
                        <input type="date" name="from" value="{{ date_from }}" class="text-sm px-2 py-1 border border-slate-300 rounded-lg">
                    </div>
                    <div>
                        <label class="block text-xs text-slate-500 mb-1">To</label>
                        <input type="date" name="to" value="{{ date_to }}" class="text-sm px-2 py-1 border border-slate-300 rounded-lg">
                    </div>
                    <button type="submit" class="px-3 py-1.5 bg-slate-800 hover:bg-slate-900 text-white text-xs font-medium rounded-lg">Show</button>
                    {% if date_from or date_to %}<a href="/statement" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-xs font-medium rounded-lg">All</a>{% endif %}
                    <button type="button" onclick="window.print()" class="px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium rounded-lg">Print</button>
                </form>
            </div>
            <div class="overflow-x-auto">
                <table class="w-full text-left border-collapse text-sm">
                    <thead>
                        <tr class="border-b-2 border-slate-300 text-xs text-slate-500 uppercase">
                            <th class="py-2 px-2 whitespace-nowrap">Date</th>
                            <th class="py-2 px-2">Details</th>
                            <th class="py-2 px-2 text-right whitespace-nowrap">Money In</th>
                            <th class="py-2 px-2 text-right whitespace-nowrap">Money Out</th>
                            <th class="py-2 px-2 text-right">Balance</th>
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                        <tr class="bg-slate-50 font-medium">
                            <td class="py-2 px-2 whitespace-nowrap">{{ date_from|uk_date if date_from else '' }}</td>
                            <td class="py-2 px-2">{{ 'Balance brought forward' if date_from else 'Opening balance' }}</td>
                            <td class="py-2 px-2"></td>
                            <td class="py-2 px-2"></td>
                            <td class="py-2 px-2 text-right whitespace-nowrap">{{ statement.opening|money }}</td>
                        </tr>
                        {% for line in statement.lines %}
                        <tr>
                            <td class="py-2 px-2 whitespace-nowrap">{{ line.date|uk_date }}</td>
                            <td class="py-2 px-2">{{ line.details }}</td>
                            <td class="py-2 px-2 text-right whitespace-nowrap text-emerald-700">{{ line.money_in|money if line.money_in else '' }}</td>
                            <td class="py-2 px-2 text-right whitespace-nowrap text-rose-700">{{ line.money_out|money if line.money_out else '' }}</td>
                            <td class="py-2 px-2 text-right whitespace-nowrap">{{ line.balance|money }}</td>
                        </tr>
                        {% else %}
                        <tr><td colspan="5" class="py-4 px-2 text-center italic text-slate-400">No payments or expenses in this period.</td></tr>
                        {% endfor %}
                    </tbody>
                    <tfoot>
                        <tr class="border-t-2 border-slate-300 font-bold">
                            <td class="py-2 px-2"></td>
                            <td class="py-2 px-2">Totals / closing balance</td>
                            <td class="py-2 px-2 text-right whitespace-nowrap text-emerald-700">{{ statement.total_in|money }}</td>
                            <td class="py-2 px-2 text-right whitespace-nowrap text-rose-700">{{ statement.total_out|money }}</td>
                            <td class="py-2 px-2 text-right whitespace-nowrap">{{ statement.closing|money }}</td>
                        </tr>
                    </tfoot>
                </table>
            </div>
            <p class="text-xs text-slate-400 mt-4">Money in = player payments logged on the Finances page. Money out = expenses.
                Printed {{ printed_on }}.</p>
        </div>

        {% elif active_tab == 'finances' %}
        <!-- FINANCES MANAGEMENT -->
        <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6 mb-8">
            <div class="bg-white p-6 rounded-xl shadow-sm border border-slate-200 h-fit">
                <h2 class="text-xl font-bold mb-4">Opening Balance</h2>
                <form method="POST" action="/finances/opening" onsubmit="requirePin(event)" class="space-y-4">
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Kitty Opening Amount (£)</label>
                        <input type="number" step="0.01" name="opening_balance" value="{{ opening_balance }}" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <button type="submit" class="w-full py-2 bg-emerald-600 hover:bg-emerald-700 text-white font-medium rounded-lg">Update Opening Balance</button>
                </form>

                <h2 class="text-xl font-bold mt-8 mb-4">Match Fee</h2>
                <form method="POST" action="/finances/fee" onsubmit="requirePin(event)" class="space-y-4">
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Fee per player for new matches (£)</label>
                        <input type="number" step="0.01" min="0" name="match_fee" value="{{ '%.2f'|format(match_fee) }}" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                        <p class="text-xs text-slate-400 mt-1">Matches already set up keep their own fee. To change one, use "Edit match details" on the Matches page.</p>
                    </div>
                    <button type="submit" class="w-full py-2 bg-emerald-600 hover:bg-emerald-700 text-white font-medium rounded-lg">Update Match Fee</button>
                </form>
            </div>

            <div class="bg-white p-6 rounded-xl shadow-sm border border-slate-200 h-fit">
                <h2 class="text-xl font-bold mb-4">Record Player Payment</h2>
                <form method="POST" action="/receipts/add" onsubmit="requirePin(event)" class="space-y-4">
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Date</label>
                        <input type="date" name="date" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Player</label>
                        <select name="player_id" class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                            {% for p in players %}
                            <option value="{{ p.id }}">{{ p.name }}</option>
                            {% endfor %}
                        </select>
                    </div>
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Amount (£)</label>
                        <input type="number" step="0.01" name="amount" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Note (Optional)</label>
                        <input type="text" name="note" placeholder="e.g., Match fees / Cash" class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <button type="submit" class="w-full py-2 bg-emerald-600 hover:bg-emerald-700 text-white font-medium rounded-lg">Log Receipt</button>
                </form>
            </div>

            <div class="bg-white p-6 rounded-xl shadow-sm border border-slate-200 h-fit">
                <h2 class="text-xl font-bold mb-4">Record Expense</h2>
                <form method="POST" action="/expenses/add" onsubmit="requirePin(event)" class="space-y-4">
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Date</label>
                        <input type="date" name="date" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Description</label>
                        <input type="text" name="description" placeholder="e.g. Catering / Balls" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <div>
                        <label class="block text-sm font-medium text-slate-600 mb-1">Amount (£)</label>
                        <input type="number" step="0.01" name="amount" required class="w-full px-3 py-2 border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500">
                    </div>
                    <button type="submit" class="w-full py-2 bg-rose-600 hover:bg-rose-700 text-white font-medium rounded-lg">Log Expense</button>
                </form>
            </div>

            <div class="bg-white p-6 rounded-xl shadow-sm border border-slate-200 space-y-6">
                <div>
                    <h3 class="font-bold text-base mb-2">Receipts History</h3>
                    <div class="overflow-x-auto max-h-48 overflow-y-auto">
                        <table class="w-full text-left border-collapse text-xs">
                            <thead>
                                <tr class="border-b border-slate-200 text-slate-500 uppercase">
                                    <th class="py-2 px-1">Date</th>
                                    <th class="py-2 px-1">Player</th>
                                    <th class="py-2 px-1">Amount</th>
                                    <th class="py-2 px-1"></th>
                                </tr>
                            </thead>
                            <tbody class="divide-y divide-slate-100">
                                {% for r in receipts %}
                                <tr>
                                    <td class="py-2 px-1">{{ r.date }}</td>
                                    <td class="py-2 px-1 font-medium">{{ r.player.name }}</td>
                                    <td class="py-2 px-1 text-emerald-600">£{{ "%.2f"|format(r.amount) }}</td>
                                    <td class="py-2 px-1 text-right"><a href="/receipts/delete/{{ r.id }}" onclick="requirePin(event)" class="text-rose-400 hover:underline">Del</a></td>
                                </tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div>
                    <h3 class="font-bold text-base mb-2">Expense History</h3>
                    <div class="overflow-x-auto max-h-48 overflow-y-auto">
                        <table class="w-full text-left border-collapse text-xs">
                            <thead>
                                <tr class="border-b border-slate-200 text-slate-500 uppercase">
                                    <th class="py-2 px-1">Date</th>
                                    <th class="py-2 px-1">Item</th>
                                    <th class="py-2 px-1">Cost</th>
                                    <th class="py-2 px-1"></th>
                                </tr>
                            </thead>
                            <tbody class="divide-y divide-slate-100">
                                {% for exp in expenses %}
                                <tr>
                                    <td class="py-2 px-1">{{ exp.date }}</td>
                                    <td class="py-2 px-1">{{ exp.description }}</td>
                                    <td class="py-2 px-1 text-rose-600">£{{ "%.2f"|format(exp.amount) }}</td>
                                    <td class="py-2 px-1 text-right"><a href="/expenses/delete/{{ exp.id }}" onclick="requirePin(event)" class="text-rose-400 hover:underline">Del</a></td>
                                </tr>
                                {% endfor %}
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>
        </div>
        {% endif %}
    </div>
</body>
</html>
"""

def get_player_stats():
    players = Player.query.order_by(Player.name.asc()).all()
    player_stats = []
    for p in players:
        match_entries = MatchPlayer.query.filter_by(player_id=p.id).all()
        played = len(match_entries)
        match_ids_played = [me.match_id for me in match_entries]
        match_ids_free = [me.match_id for me in match_entries if me.free]
        # Each match charges its own fee; freebies are not charged
        total_owed = round(sum(me.match.fee for me in match_entries if not me.free), 2)

        # Payments come only from the Receipts logged on the Finances page
        total_paid = round(db.session.query(db.func.sum(Receipt.amount)).filter_by(player_id=p.id).scalar() or 0.0, 2)

        balance = round(total_owed - total_paid, 2)   # above 0 = owes, below 0 = in credit
        player_stats.append({
            'player': p,
            'matches_played': played,
            'match_ids_played': match_ids_played,
            'match_ids_free': match_ids_free,
            'freebies': len(match_ids_free),
            'total_owed': total_owed,
            'total_paid': total_paid,
            'outstanding': max(0.0, balance),
            'credit': max(0.0, -balance),
        })
    return player_stats

def get_financial_summary(player_stats):
    opening_balance = float(get_setting('opening_balance', '0.0'))

    total_receipts = db.session.query(db.func.sum(Receipt.amount)).scalar() or 0.0
    total_expenses = db.session.query(db.func.sum(Expense.amount)).scalar() or 0.0

    total_kitty = opening_balance + total_receipts - total_expenses
    outstanding_fees = sum(stat['outstanding'] for stat in player_stats)
    total_credit = sum(stat['credit'] for stat in player_stats)

    return opening_balance, total_kitty, outstanding_fees, total_credit

@app.route('/login', methods=['POST'])
def login():
    pin = request.form.get('pin')
    if pin == ADMIN_PIN:
        session['admin'] = True
    return redirect(request.referrer or url_for('index'))

@app.route('/logout')
def logout():
    session.pop('admin', None)
    return redirect(request.referrer or url_for('index'))

@app.route('/')
def index():
    player_stats = get_player_stats()
    _, total_kitty, outstanding_fees, total_credit = get_financial_summary(player_stats)
    total_matches = Match.query.count()
    matches_played_count = Match.query.filter(Match.lineup.any()).count()

    return render_template_string(TEMPLATE, active_tab='dashboard', total_kitty=total_kitty, outstanding_fees=outstanding_fees, total_credit=total_credit, total_matches=total_matches, matches_played_count=matches_played_count, player_stats=player_stats)

@app.route('/grid')
def grid_view():
    matches = Match.query.order_by(Match.date.asc()).all()
    player_stats = get_player_stats()
    return render_template_string(TEMPLATE, active_tab='grid', matches=matches, player_stats=player_stats)

@app.route('/players')
def players_page():
    players = Player.query.order_by(Player.name.asc()).all()
    return render_template_string(TEMPLATE, active_tab='players', players=players)

@app.route('/players/add', methods=['POST'])
def add_player():
    if not session.get('admin'):
        return redirect(url_for('players_page'))
    name = request.form.get('name')
    if name:
        db.session.add(Player(name=name))
        db.session.commit()
    return redirect(url_for('players_page'))

@app.route('/players/toggle/<int:player_id>')
def toggle_player(player_id):
    if not session.get('admin'):
        return redirect(url_for('players_page'))
    p = Player.query.get_or_404(player_id)
    p.active = not p.active
    db.session.commit()
    return redirect(url_for('players_page'))

@app.route('/matches')
def matches_page():
    players = Player.query.order_by(Player.name.asc()).all()
    matches = Match.query.order_by(Match.date.desc()).all()
    return render_template_string(TEMPLATE, active_tab='matches', players=players, matches=matches, match_fee=current_match_fee())

@app.route('/matches/add', methods=['POST'])
def add_match():
    if not session.get('admin'):
        return redirect(url_for('matches_page'))
    date = request.form.get('date')
    opponent = request.form.get('opponent')
    venue = request.form.get('venue')
    fee = parse_money(request.form.get('fee'))
    if fee is None:
        fee = current_match_fee()
    if date and opponent:
        db.session.add(Match(date=date, opponent=opponent, venue=venue, fee=fee))
        db.session.commit()
    return redirect(url_for('matches_page'))

@app.route('/matches/edit/<int:match_id>', methods=['POST'])
def edit_match(match_id):
    if not session.get('admin'):
        return redirect(url_for('matches_page'))
    m = Match.query.get_or_404(match_id)
    date = request.form.get('date')
    opponent = (request.form.get('opponent') or '').strip()
    venue = request.form.get('venue')
    fee = parse_money(request.form.get('fee'))
    if date:
        m.date = date
    if opponent:
        m.opponent = opponent
    if venue in ('Home', 'Away'):
        m.venue = venue
    if fee is not None:
        m.fee = fee
    db.session.commit()
    return redirect(url_for('matches_page'))

@app.route('/matches/delete/<int:match_id>')
def delete_match(match_id):
    if not session.get('admin'):
        return redirect(url_for('matches_page'))
    m = Match.query.get_or_404(match_id)
    db.session.delete(m)
    db.session.commit()
    return redirect(url_for('matches_page'))

@app.route('/matches/lineup/<int:match_id>', methods=['POST'])
def save_lineup(match_id):
    """Save the ticked players for a match (Played and Freebie ticks)."""
    if not session.get('admin'):
        return redirect(url_for('matches_page'))
    m = Match.query.get_or_404(match_id)
    valid_ids = {p.id for p in Player.query.all()}
    free_ids = {int(x) for x in request.form.getlist('free') if x.isdigit()} & valid_ids
    played_ids = ({int(x) for x in request.form.getlist('played') if x.isdigit()} & valid_ids) | free_ids

    current = {mp.player_id: mp for mp in m.lineup}
    for player_id, mp in current.items():
        if player_id not in played_ids:
            db.session.delete(mp)              # unticked: remove from this match
        else:
            mp.free = player_id in free_ids    # still playing: update freebie
    for player_id in played_ids - set(current):
        db.session.add(MatchPlayer(match_id=m.id, player_id=player_id, free=player_id in free_ids))
    db.session.commit()
    return redirect(url_for('matches_page') + f'#match-{m.id}')

# ---------------- Handicap tournament: logic ----------------
def game_winner(g):
    """'A' or 'B' once a game is won (reached the target and 2 clear), else None."""
    if g.score_a >= GAME_TARGET and g.score_a - g.score_b >= 2:
        return 'A'
    if g.score_b >= GAME_TARGET and g.score_b - g.score_a >= 2:
        return 'B'
    return None

def match_info(tm):
    game_winners = [game_winner(g) for g in tm.games]
    games_a = game_winners.count('A')
    games_b = game_winners.count('B')
    winner = 'A' if games_a >= GAMES_TO_WIN else 'B' if games_b >= GAMES_TO_WIN else None
    last = tm.games[-1] if tm.games else None
    current = last if (last and game_winners[-1] is None) else None
    info = {'match': tm, 'game_winners': game_winners, 'games_a': games_a, 'games_b': games_b,
            'winner': winner, 'current': current, 'last': last,
            'next_number': len(tm.games) + 1,
            'default_a': last.start_a if last else 0, 'default_b': last.start_b if last else 0,
            'default_server': (game_winners[-1] or 'A') if last else 'A',
            'game_point': ''}
    if current:
        for side, mine, theirs, player in (('A', current.score_a, current.score_b, tm.player_a),
                                           ('B', current.score_b, current.score_a, tm.player_b)):
            if mine + 1 >= GAME_TARGET and mine + 1 - theirs >= 2:
                games_won = games_a if side == 'A' else games_b
                ball = 'Match ball' if games_won == GAMES_TO_WIN - 1 else 'Game ball'
                info['game_point'] = f"{ball} {player.name}"
    return info

def tournament_standings(event=None):
    """Leaderboard for one event ('Main' or 'Plate'), or both together when event is None."""
    rows = {}
    matches = TMatch.query.filter_by(event=event).all() if event else TMatch.query.all()
    for tm in matches:
        info = match_info(tm)
        for side, player in (('A', tm.player_a), ('B', tm.player_b)):
            r = rows.setdefault(player.id, {'name': player.name, 'played': 0, 'won': 0, 'lost': 0,
                                            'games_for': 0, 'games_against': 0, 'games_played': 0, 'points_diff': 0, 'out': False})
            mine, theirs = (info['games_a'], info['games_b']) if side == 'A' else (info['games_b'], info['games_a'])
            r['games_for'] += mine
            r['games_against'] += theirs
            r['games_played'] += mine + theirs
            for g in tm.games:
                if game_winner(g):
                    r['points_diff'] += (g.score_a - g.score_b) if side == 'A' else (g.score_b - g.score_a)
            if info['winner']:
                r['played'] += 1
                if info['winner'] == side:
                    r['won'] += 1
                else:
                    r['lost'] += 1
                    r['out'] = True
    return sorted(rows.values(), key=lambda r: (-r['won'], r['lost'], -(r['games_for'] - r['games_against']), -r['points_diff'], r['name']))

def parse_int(value):
    try:
        # accept the long minus sign some keyboards type, and a leading +
        return int(str(value).strip().replace('\u2212', '-').replace('\u2013', '-').lstrip('+'))
    except (TypeError, ValueError):
        return None

@app.template_global()
def pcol(player, side='A'):
    """(background, text) colour for a tournament player; defaults blue for the first player, red for the second."""
    default = 'blue' if side == 'A' else 'red'
    return PLAYER_COLOURS.get(getattr(player, 'colour', '') or default, PLAYER_COLOURS[default])

def scorecard_columns(g):
    """A traditional marker's card for one game: each column is a rally.
    The server's row shows their score and service box (R/L) before the rally; '/' marks a hand-out."""
    a, b = g.start_a, g.start_b
    cols = [{'A': str(a), 'B': str(b), 'kind': 'start'}]
    known = len(g.serve_log) // 2
    offset = len(g.points) - known          # rallies before serve tracking started have no serve info
    for i, winner in enumerate(g.points):
        cell = {'A': '', 'B': '', 'kind': 'rally'}
        server = side = None
        if i >= offset:
            j = 2 * (i - offset)
            server, side = g.serve_log[j], g.serve_log[j + 1]
            cell[server] = f"{a if server == 'A' else b}{side}" + ('/' if winner != server else '')
        if winner == 'A':
            a += 1
        else:
            b += 1
        if not server:
            cell[winner] = str(a if winner == 'A' else b)
        cols.append(cell)
    cols.append({'A': str(a), 'B': str(b), 'kind': 'end'})
    return cols

@app.route('/tournament')
def tournament_page():
    tplayers = TPlayer.query.order_by(TPlayer.name.asc()).all()
    rounds, standings = {}, {}
    used = set()
    max_round = 1
    for ev in ('Main', 'Plate'):
        matches = TMatch.query.filter_by(event=ev).order_by(TMatch.round.asc(), TMatch.id.asc()).all()
        grouped = {}
        for tm in matches:
            grouped.setdefault(tm.round, []).append(match_info(tm))
            used.update((tm.player_a_id, tm.player_b_id))
            max_round = max(max_round, tm.round)
        rounds[ev] = sorted(grouped.items())
        standings[ev] = tournament_standings(ev)
    standings['Overall'] = tournament_standings()
    names = {tp.name.strip().lower() for tp in tplayers}
    squad_not_added = sum(1 for p in Player.query.filter_by(active=True).all() if p.name.strip().lower() not in names)
    return render_template_string(TEMPLATE, active_tab='tournament', tplayers=tplayers, rounds=rounds,
                                  standings=standings, used_player_ids=used, next_round=max_round,
                                  squad_not_added=squad_not_added, game_target=GAME_TARGET, player_colours=PLAYER_COLOURS,
                                  message=request.args.get('msg', ''))

@app.route('/tournament/players/add', methods=['POST'])
def tournament_add_player():
    if session.get('admin'):
        name = (request.form.get('name') or '').strip()
        if name:
            db.session.add(TPlayer(name=name))
            db.session.commit()
    return redirect(url_for('tournament_page'))

@app.route('/tournament/players/add_squad', methods=['POST'])
def tournament_add_squad():
    if session.get('admin'):
        names = {tp.name.strip().lower() for tp in TPlayer.query.all()}
        for p in Player.query.filter_by(active=True).all():
            if p.name.strip().lower() not in names:
                db.session.add(TPlayer(name=p.name.strip()))
        db.session.commit()
    return redirect(url_for('tournament_page'))

@app.route('/tournament/players/rename/<int:tp_id>', methods=['POST'])
def tournament_rename_player(tp_id):
    if session.get('admin'):
        tp = db.get_or_404(TPlayer, tp_id)
        name = (request.form.get('name') or '').strip()
        if name:
            tp.name = name
            db.session.commit()
    return redirect(url_for('tournament_page'))

@app.route('/tournament/players/colour/<int:tp_id>', methods=['POST'])
def tournament_player_colour(tp_id):
    if session.get('admin'):
        tp = db.get_or_404(TPlayer, tp_id)
        colour = request.form.get('colour', '')
        if colour in PLAYER_COLOURS or colour == '':
            tp.colour = colour
            db.session.commit()
    return redirect(request.referrer or url_for('tournament_page'))

@app.route('/tournament/scorecard/<int:tm_id>')
def scorecard_page(tm_id):
    tm = db.get_or_404(TMatch, tm_id)
    info = match_info(tm)
    cards = [{'game': g, 'columns': scorecard_columns(g), 'winner': info['game_winners'][n]} for n, g in enumerate(tm.games)]
    return render_template_string(TEMPLATE, active_tab='scorecard', info=info, cards=cards)

@app.route('/tournament/players/delete/<int:tp_id>', methods=['POST'])
def tournament_delete_player(tp_id):
    if session.get('admin'):
        tp = db.get_or_404(TPlayer, tp_id)
        in_use = TMatch.query.filter((TMatch.player_a_id == tp_id) | (TMatch.player_b_id == tp_id)).first()
        if not in_use:
            db.session.delete(tp)
            db.session.commit()
    return redirect(url_for('tournament_page'))

@app.route('/tournament/matches/add', methods=['POST'])
def tournament_add_match():
    if not session.get('admin'):
        return redirect(url_for('tournament_page'))
    event = request.form.get('event')
    rnd = parse_int(request.form.get('round'))
    a = parse_int(request.form.get('player_a'))
    b = parse_int(request.form.get('player_b'))
    if event not in ('Main', 'Plate') or not rnd or rnd < 1 or not a or not b:
        return redirect(url_for('tournament_page', msg='Please fill in every box.'))
    if a == b:
        return redirect(url_for('tournament_page', msg='A player cannot play against themselves.'))
    if not db.session.get(TPlayer, a) or not db.session.get(TPlayer, b):
        return redirect(url_for('tournament_page', msg='Player not found.'))
    # Optional: game scores for a match that was already played
    played, wins = [], {'A': 0, 'B': 0}
    for n in (1, 2, 3):
        ra, rb = (request.form.get(f'ga{n}') or '').strip(), (request.form.get(f'gb{n}') or '').strip()
        if not ra and not rb:
            continue
        sa, sb = parse_int(ra), parse_int(rb)
        if sa is None or sb is None:
            return redirect(url_for('tournament_page', msg=f'Game {n}: please type both scores as whole numbers.'))
        g = TGame(number=len(played) + 1, start_a=0, start_b=0, score_a=sa, score_b=sb, points='', typed_in=True)
        w = game_winner(g)
        if not w:
            return redirect(url_for('tournament_page', msg=f'Game {n}: {sa}-{sb} is not a finished game (first to {GAME_TARGET}, 2 clear).'))
        if max(wins.values()) >= GAMES_TO_WIN:
            return redirect(url_for('tournament_page', msg=f'Game {n} is not needed: the match was already won.'))
        wins[w] += 1
        played.append(g)
    tm = TMatch(event=event, round=rnd, player_a_id=a, player_b_id=b)
    tm.games = played
    db.session.add(tm)
    db.session.commit()
    return redirect(url_for('tournament_page'))

@app.route('/tournament/matches/delete/<int:tm_id>', methods=['POST'])
def tournament_delete_match(tm_id):
    if session.get('admin'):
        tm = db.get_or_404(TMatch, tm_id)
        if not tm.games:
            db.session.delete(tm)
            db.session.commit()
            return redirect(url_for('tournament_page'))
    return redirect(url_for('score_page', tm_id=tm_id))

@app.route('/tournament/score/<int:tm_id>')
def score_page(tm_id):
    tm = db.get_or_404(TMatch, tm_id)
    return render_template_string(TEMPLATE, active_tab='score', info=match_info(tm), message=request.args.get('msg', ''))

def back_to_score(tm_id, msg=''):
    return redirect(url_for('score_page', tm_id=tm_id, msg=msg) if msg else url_for('score_page', tm_id=tm_id), code=303)

@app.route('/tournament/score/<int:tm_id>/start', methods=['POST'])
def score_start_game(tm_id):
    tm = db.get_or_404(TMatch, tm_id)
    if not session.get('admin'):
        return back_to_score(tm_id)
    info = match_info(tm)
    if info['current'] or info['winner'] or len(tm.games) >= 3:
        return back_to_score(tm_id)
    sa, sb = parse_int(request.form.get('start_a')), parse_int(request.form.get('start_b'))
    if sa is None or sb is None or not (-50 <= sa < GAME_TARGET) or not (-50 <= sb < GAME_TARGET):
        return back_to_score(tm_id, f'Starting handicaps must be whole numbers below {GAME_TARGET}.')
    first = request.form.get('serve_by')
    db.session.add(TGame(match_id=tm.id, number=info['next_number'], start_a=sa, start_b=sb, score_a=sa, score_b=sb, points='',
                         serve_by=first if first in ('A', 'B') else '', serve_side='R'))
    db.session.commit()
    return back_to_score(tm_id)

@app.route('/tournament/score/<int:tm_id>/typed', methods=['POST'])
def score_typed_game(tm_id):
    """Save the final score of a game that was played before live scoring."""
    tm = db.get_or_404(TMatch, tm_id)
    if not session.get('admin'):
        return back_to_score(tm_id)
    info = match_info(tm)
    if info['current'] or info['winner'] or len(tm.games) >= 3:
        return back_to_score(tm_id)
    sa, sb = parse_int(request.form.get('score_a')), parse_int(request.form.get('score_b'))
    if sa is None or sb is None:
        return back_to_score(tm_id, 'Please type both scores.')
    g = TGame(match_id=tm.id, number=info['next_number'], start_a=0, start_b=0, score_a=sa, score_b=sb, points='', typed_in=True)
    if not game_winner(g):
        return back_to_score(tm_id, f'{sa}-{sb} is not a finished game (first to {GAME_TARGET}, 2 clear).')
    db.session.add(g)
    db.session.commit()
    return back_to_score(tm_id)

@app.route('/tournament/score/<int:tm_id>/point', methods=['POST'])
def score_point(tm_id):
    tm = db.get_or_404(TMatch, tm_id)
    if not session.get('admin'):
        return back_to_score(tm_id)
    g = match_info(tm)['current']
    side = request.form.get('side')
    # 'expect' stops a double tap (or a second phone) adding the same point twice
    if g and side in ('A', 'B') and parse_int(request.form.get('expect')) == len(g.points):
        if side == 'A':
            g.score_a += 1
        else:
            g.score_b += 1
        g.points += side
        if g.serve_by in ('A', 'B'):
            g.serve_log += g.serve_by + g.serve_side
            if side == g.serve_by:
                g.serve_side = 'L' if g.serve_side == 'R' else 'R'   # server won: keeps serve, changes side
            else:
                g.serve_by, g.serve_side = side, 'R'                 # hand-out: new server starts on the right
        db.session.commit()
    return back_to_score(tm_id)

@app.route('/tournament/score/<int:tm_id>/serve', methods=['POST'])
def score_set_serve(tm_id):
    tm = db.get_or_404(TMatch, tm_id)
    if not session.get('admin'):
        return back_to_score(tm_id)
    g = match_info(tm)['current']
    by, side = request.form.get('serve_by'), request.form.get('serve_side')
    if g and by in ('A', 'B') and side in ('R', 'L'):
        g.serve_by, g.serve_side = by, side
        db.session.commit()
    return back_to_score(tm_id)

@app.route('/tournament/score/<int:tm_id>/undo', methods=['POST'])
def score_undo(tm_id):
    tm = db.get_or_404(TMatch, tm_id)
    if not session.get('admin'):
        return back_to_score(tm_id)
    g = tm.games[-1] if tm.games else None
    if g and g.points and parse_int(request.form.get('expect')) == len(g.points):
        if g.points[-1] == 'A':
            g.score_a -= 1
        else:
            g.score_b -= 1
        g.points = g.points[:-1]
        if g.serve_log:
            g.serve_by, g.serve_side = g.serve_log[-2], g.serve_log[-1]
            g.serve_log = g.serve_log[:-2]
        db.session.commit()
    return back_to_score(tm_id)

@app.route('/tournament/score/<int:tm_id>/remove_game', methods=['POST'])
def score_remove_game(tm_id):
    tm = db.get_or_404(TMatch, tm_id)
    if not session.get('admin'):
        return back_to_score(tm_id)
    g = tm.games[-1] if tm.games else None
    if g and not g.points:          # only a game with no live points left (use Undo first)
        db.session.delete(g)
        db.session.commit()
    return back_to_score(tm_id)

def build_statement(date_from='', date_to=''):
    """Kitty statement: opening balance, then payments in and expenses out by date, with a running balance.
    With a 'from' date, everything before it is rolled into the balance brought forward."""
    entries = []
    for r in Receipt.query.all():
        details = f"Payment - {r.player.name}" + (f" ({r.note})" if r.note else "")
        entries.append({'date': r.date, 'order': 0, 'id': r.id, 'details': details, 'money_in': r.amount, 'money_out': 0.0})
    for e in Expense.query.all():
        entries.append({'date': e.date, 'order': 1, 'id': e.id, 'details': e.description, 'money_in': 0.0, 'money_out': e.amount})
    entries.sort(key=lambda x: (x['date'], x['order'], x['id']))

    opening = float(get_setting('opening_balance', '0.0'))
    lines = []
    for x in entries:
        if date_from and x['date'] < date_from:
            opening += x['money_in'] - x['money_out']    # before the period: into balance brought forward
        elif not date_to or x['date'] <= date_to:
            lines.append(x)

    balance = round(opening, 2)
    for x in lines:
        balance = round(balance + x['money_in'] - x['money_out'], 2)
        x['balance'] = balance
    return {
        'opening': round(opening, 2),
        'lines': lines,
        'total_in': round(sum(x['money_in'] for x in lines), 2),
        'total_out': round(sum(x['money_out'] for x in lines), 2),
        'closing': balance,
    }

@app.template_filter('money')
def money_filter(value):
    value = value or 0.0
    return f"-£{abs(value):,.2f}" if value < 0 else f"£{value:,.2f}"

@app.template_filter('uk_date')
def uk_date_filter(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').strftime('%d %b %Y')
    except (TypeError, ValueError):
        return value or ''

def clean_date(value):
    try:
        return datetime.strptime(value or '', '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        return ''

@app.route('/statement')
def statement_page():
    date_from = clean_date(request.args.get('from'))
    date_to = clean_date(request.args.get('to'))
    return render_template_string(TEMPLATE, active_tab='statement', statement=build_statement(date_from, date_to),
                                  date_from=date_from, date_to=date_to,
                                  printed_on=datetime.now().strftime('%d %b %Y %H:%M'))

@app.route('/finances')
def finances_page():
    opening_setting = Setting.query.filter_by(key='opening_balance').first()
    opening_balance = opening_setting.value if opening_setting else "0.0"
    expenses = Expense.query.order_by(Expense.date.desc()).all()
    receipts = Receipt.query.order_by(Receipt.date.desc()).all()
    players = Player.query.order_by(Player.name.asc()).all()
    return render_template_string(TEMPLATE, active_tab='finances', opening_balance=opening_balance, match_fee=current_match_fee(), expenses=expenses, receipts=receipts, players=players)

@app.route('/finances/opening', methods=['POST'])
def update_opening():
    if not session.get('admin'):
        return redirect(url_for('finances_page'))
    val = request.form.get('opening_balance')
    if val:
        setting = Setting.query.filter_by(key='opening_balance').first()
        if setting:
            setting.value = val
        else:
            db.session.add(Setting(key='opening_balance', value=val))
        db.session.commit()
    return redirect(url_for('finances_page'))

@app.route('/finances/fee', methods=['POST'])
def update_match_fee():
    if not session.get('admin'):
        return redirect(url_for('finances_page'))
    fee = parse_money(request.form.get('match_fee'))
    if fee is not None:
        save_setting('match_fee', str(fee))
    return redirect(url_for('finances_page'))

@app.route('/receipts/add', methods=['POST'])
def add_receipt():
    if not session.get('admin'):
        return redirect(url_for('finances_page'))
    date = request.form.get('date')
    player_id = request.form.get('player_id')
    amount = request.form.get('amount')
    note = request.form.get('note', '')
    if date and player_id and amount:
        db.session.add(Receipt(date=date, player_id=int(player_id), amount=float(amount), note=note))
        db.session.commit()
    return redirect(url_for('finances_page'))

@app.route('/receipts/delete/<int:receipt_id>')
def delete_receipt(receipt_id):
    if not session.get('admin'):
        return redirect(url_for('finances_page'))
    rcpt = Receipt.query.get_or_404(receipt_id)
    db.session.delete(rcpt)
    db.session.commit()
    return redirect(url_for('finances_page'))

@app.route('/expenses/add', methods=['POST'])
def add_expense():
    if not session.get('admin'):
        return redirect(url_for('finances_page'))
    date = request.form.get('date')
    description = request.form.get('description')
    amount = request.form.get('amount')
    if date and description and amount:
        db.session.add(Expense(date=date, description=description, amount=float(amount)))
        db.session.commit()
    return redirect(url_for('finances_page'))

@app.route('/expenses/delete/<int:exp_id>')
def delete_expense(exp_id):
    if not session.get('admin'):
        return redirect(url_for('finances_page'))
    exp = Expense.query.get_or_404(exp_id)
    db.session.delete(exp)
    db.session.commit()
    return redirect(url_for('finances_page'))

if __name__ == '__main__':
    # Only for testing. On the server, gunicorn runs the app (see the squash service).
    app.run(host='127.0.0.1', port=5001)
