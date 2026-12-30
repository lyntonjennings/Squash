from flask import Flask, render_template, render_template_string, request, redirect, url_for, session, jsonify
import json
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

class ScoredMatch(db.Model):
    """A match scored with the Scorer. The full rally-by-rally record is kept as JSON in 'data'."""
    id = db.Column(db.Integer, primary_key=True)
    created = db.Column(db.String(20), nullable=False)       # 'YYYY-MM-DD HH:MM'
    updated = db.Column(db.String(20), nullable=False)
    player1 = db.Column(db.String(100), nullable=False)
    player2 = db.Column(db.String(100), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='in_progress')   # 'in_progress' or 'completed'
    games_score = db.Column(db.String(10), nullable=False, default='0-0')
    score_line = db.Column(db.String(120), nullable=False, default='')        # e.g. "15-5, 15-1"
    winner = db.Column(db.String(100), nullable=False, default='')
    data = db.Column(db.Text, nullable=False)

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
                <a href="/scorer" class="px-4 py-2 bg-emerald-50 hover:bg-emerald-100 text-emerald-800 rounded-lg text-sm font-medium">Scorer</a>
                
                {% if session.get('admin') %}
                    <span class="ml-2 px-3 py-1 bg-emerald-100 text-emerald-800 text-xs font-bold rounded-full">Unlocked (Admin)</span>
                    <a href="/logout" class="px-3 py-1 bg-rose-100 hover:bg-rose-200 text-rose-700 text-xs font-medium rounded-lg">Lock</a>
                {% else %}
                    <button onclick="openPinModal()" class="ml-2 px-3 py-1 bg-amber-100 hover:bg-amber-200 text-amber-800 text-xs font-semibold rounded-lg">Enter PIN</button>
                {% endif %}
            </div>
        </header>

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

        {% elif active_tab == 'scorer' %}
        <!-- SCORER: MATCH LIST -->
        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-4 sm:p-6">
            <div class="flex flex-wrap items-center justify-between gap-3 mb-4">
                <div>
                    <h2 class="text-xl font-bold">Scorer</h2>
                    <p class="text-sm text-slate-500">Score a match on your phone; results are saved here.</p>
                </div>
                {% if session.get('admin') %}
                <a href="/scorer/new" class="px-5 py-3 bg-slate-800 hover:bg-slate-900 text-white font-semibold rounded-xl">+ New match</a>
                {% else %}
                <button onclick="openPinModal()" class="px-4 py-2 bg-amber-100 hover:bg-amber-200 text-amber-800 text-sm font-semibold rounded-lg">Enter PIN to score</button>
                {% endif %}
            </div>
            {% if message %}<p class="text-sm text-rose-600 mb-3">{{ message }}</p>{% endif %}

            {% if in_progress %}
            <h3 class="text-sm font-semibold text-slate-500 uppercase mb-2">In progress</h3>
            <div class="space-y-2 mb-6">
                {% for m in in_progress %}
                <div class="border border-amber-200 bg-amber-50 rounded-lg p-3 flex flex-wrap items-center justify-between gap-2">
                    <div class="text-sm">
                        <div class="font-semibold">{{ m.player1 }} v {{ m.player2 }}</div>
                        <div class="text-xs text-slate-500">Started {{ m.created|uk_date_time }} &middot; games {{ m.games_score }}{% if m.score_line %} &middot; {{ m.score_line }}{% endif %}</div>
                    </div>
                    <div class="flex items-center gap-2">
                        {% if session.get('admin') %}
                        <a href="/scorer/play/{{ m.id }}" class="px-4 py-2 bg-amber-500 hover:bg-amber-600 text-white text-sm font-semibold rounded-lg">Resume</a>
                        <form method="POST" action="/scorer/delete/{{ m.id }}" onsubmit="if (!confirm('Delete this unfinished match?')) event.preventDefault()">
                            <button type="submit" class="text-xs text-rose-500 hover:underline">Delete</button>
                        </form>
                        {% endif %}
                    </div>
                </div>
                {% endfor %}
            </div>
            {% endif %}

            <h3 class="text-sm font-semibold text-slate-500 uppercase mb-2">Results</h3>
            <div class="overflow-x-auto">
                <table class="w-full text-left border-collapse text-sm">
                    <thead>
                        <tr class="border-b border-slate-200 text-xs text-slate-500 uppercase">
                            <th class="py-2 px-2">Date</th>
                            <th class="py-2 px-2">Match</th>
                            <th class="py-2 px-2 text-center">Games</th>
                            <th class="py-2 px-2">Scores</th>
                            <th class="py-2 px-2"></th>
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                        {% for m in completed %}
                        <tr>
                            <td class="py-2 px-2 whitespace-nowrap">{{ m.created|uk_date_time }}</td>
                            <td class="py-2 px-2">
                                <span class="{% if m.winner == m.player1 %}font-bold text-emerald-700{% endif %}">{{ m.player1 }}</span> v
                                <span class="{% if m.winner == m.player2 %}font-bold text-emerald-700{% endif %}">{{ m.player2 }}</span>
                            </td>
                            <td class="py-2 px-2 text-center font-semibold">{{ m.games_score }}</td>
                            <td class="py-2 px-2 text-slate-600 whitespace-nowrap">{{ m.score_line }}</td>
                            <td class="py-2 px-2 text-right"><a href="/scorer/view/{{ m.id }}" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-xs font-medium rounded-lg">View</a></td>
                        </tr>
                        {% else %}
                        <tr><td colspan="5" class="py-4 px-2 text-center italic text-slate-400">No finished matches yet.</td></tr>
                        {% endfor %}
                    </tbody>
                </table>
            </div>
        </div>

        {% elif active_tab == 'scorer_view' %}
        <!-- SCORER: ONE MATCH -->
        <div class="bg-white rounded-xl shadow-sm border border-slate-200 p-4 sm:p-6 print:shadow-none print:border-0 print:p-0">
            <div class="flex flex-wrap items-start justify-between gap-2 mb-4">
                <div>
                    <a href="/scorer" class="print:hidden text-sm text-slate-600 hover:text-emerald-700">&larr; Scorer</a>
                    <h2 class="text-xl font-bold mt-1">
                        <span style="color: {{ view.colours[0] }}">{{ view.names[0] }}</span> v
                        <span style="color: {{ view.colours[1] }}">{{ view.names[1] }}</span>
                    </h2>
                    <p class="text-sm text-slate-600">{{ m.created|uk_date_time }} &middot; PAR {{ view.target }}, best of {{ view.best_of }}
                        {% if view.winner %}&middot; won by <b>{{ view.winner }}</b> {{ m.games_score }}{% else %}&middot; <span class="text-amber-600 font-semibold">in progress</span>{% endif %}</p>
                    {% if view.end_reason %}<p class="text-sm text-slate-500">{{ view.end_reason }}</p>{% endif %}
                </div>
                <div class="print:hidden flex gap-2">
                    <button type="button" onclick="window.print()" class="px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium rounded-lg">Print</button>
                    {% if session.get('admin') %}
                    <form method="POST" action="/scorer/delete/{{ m.id }}" onsubmit="if (!confirm('Delete this match result for good?')) event.preventDefault()">
                        <button type="submit" class="px-3 py-1.5 bg-rose-50 hover:bg-rose-100 text-rose-600 text-xs font-medium rounded-lg">Delete</button>
                    </form>
                    {% endif %}
                </div>
            </div>

            <div class="overflow-x-auto mb-6">
                <table class="w-full text-left border-collapse text-sm">
                    <thead>
                        <tr class="border-b border-slate-200 text-xs text-slate-500 uppercase">
                            <th class="py-2 px-2">Game</th>
                            <th class="py-2 px-2 text-center">Handicap start</th>
                            <th class="py-2 px-2 text-center">{{ view.names[0] }}</th>
                            <th class="py-2 px-2 text-center">{{ view.names[1] }}</th>
                            <th class="py-2 px-2 text-right">Time</th>
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-slate-100">
                        {% for g in view.games %}
                        <tr>
                            <td class="py-2 px-2">#{{ g.n }}</td>
                            <td class="py-2 px-2 text-center text-slate-500">{{ g.start[0] }} / {{ g.start[1] }}</td>
                            <td class="py-2 px-2 text-center {% if g.winner == 0 %}font-bold text-emerald-700{% endif %}">{{ g.score[0] }}</td>
                            <td class="py-2 px-2 text-center {% if g.winner == 1 %}font-bold text-emerald-700{% endif %}">{{ g.score[1] }}</td>
                            <td class="py-2 px-2 text-right">{{ g.time }}</td>
                        </tr>
                        {% endfor %}
                        <tr class="font-semibold">
                            <td class="py-2 px-2">Total</td><td></td>
                            <td class="py-2 px-2 text-center">{{ view.totals[0] }}</td>
                            <td class="py-2 px-2 text-center">{{ view.totals[1] }}</td>
                            <td class="py-2 px-2 text-right">{{ view.total_time }}</td>
                        </tr>
                    </tbody>
                </table>
            </div>

            <h3 class="font-bold mb-1">Score card</h3>
            <p class="text-xs text-slate-500 mb-3">Each column is a rally: the winner's new score and the box they serve from next (R/L).
                ST = stroke, NL = no let, LET = let (replayed), CW / CS / CG = conduct warning / stroke / game, RET = conceded. First column = starting handicap.</p>
            {% for g in view.games %}
            <div class="mb-5">
                <h4 class="text-sm font-semibold mb-1">Game {{ g.n }} <span class="font-normal text-slate-500">&middot; {{ g.score[0] }}-{{ g.score[1] }}</span></h4>
                <div class="overflow-x-auto">
                    <table class="border-collapse text-xs font-mono">
                        {% for side in [0, 1] %}
                        <tr>
                            <th class="sticky left-0 bg-white border border-slate-300 px-2 py-1.5 text-left font-sans font-semibold whitespace-nowrap" style="border-left: 6px solid {{ view.colours[side] }}">{{ view.names[side] }}</th>
                            <td class="border border-slate-300 px-1.5 py-1.5 text-center bg-slate-100 text-slate-600">{{ g.start[side] }}</td>
                            {% for cell in g.cells %}
                            <td class="border border-slate-300 px-1.5 py-1.5 text-center whitespace-nowrap min-w-[2.4rem]">{{ cell[side] }}</td>
                            {% endfor %}
                        </tr>
                        {% endfor %}
                    </table>
                </div>
            </div>
            {% else %}
            <p class="text-sm italic text-slate-400">No games played.</p>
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

# ---------------- Scorer ----------------
def scorer_summary(state):
    """Work out the summary fields shown in the match list from a saved scorer state."""
    games = [g for g in state.get('games', []) if isinstance(g, dict)]
    won = [sum(1 for g in games if g.get('winner') == i) for i in (0, 1)]
    names = [str(p.get('name', '')).strip()[:100] for p in state.get('p', [{}, {}])[:2]]
    line = ', '.join(f"{g.get('score', [0, 0])[0]}-{g.get('score', [0, 0])[1]}" for g in games)
    w = state.get('winner')
    return {'names': names, 'games_score': f"{won[0]}-{won[1]}", 'score_line': line[:120],
            'winner': names[w] if w in (0, 1) and state.get('status') == 'done' else '',
            'completed': state.get('status') == 'done'}

def known_player_names():
    names = {p.name.strip() for p in Player.query.all()}
    for m in ScoredMatch.query.all():
        names.update((m.player1, m.player2))
    return sorted(n for n in names if n)

@app.template_filter('uk_date_time')
def uk_date_time_filter(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d %H:%M').strftime('%d/%m/%Y %H:%M')
    except (TypeError, ValueError):
        return value or ''

@app.route('/scorer')
def scorer_list():
    matches = ScoredMatch.query.order_by(ScoredMatch.id.desc()).all()
    return render_template_string(TEMPLATE, active_tab='scorer',
                                  in_progress=[m for m in matches if m.status != 'completed'],
                                  completed=[m for m in matches if m.status == 'completed'],
                                  message=request.args.get('msg', ''))

@app.route('/scorer/new')
def scorer_new():
    if not session.get('admin'):
        return redirect(url_for('scorer_list', msg='Enter the PIN first to score a match.'))
    return render_template('scorer.html', state=None, match_id=None, names=known_player_names())

@app.route('/scorer/play/<int:match_id>')
def scorer_play(match_id):
    if not session.get('admin'):
        return redirect(url_for('scorer_list', msg='Enter the PIN first to score a match.'))
    m = db.get_or_404(ScoredMatch, match_id)
    if m.status == 'completed':
        return redirect(url_for('scorer_view', match_id=m.id))
    return render_template('scorer.html', state=json.loads(m.data), match_id=m.id, names=known_player_names())

@app.route('/scorer/api/save', methods=['POST'])
def scorer_save():
    if not session.get('admin'):
        return jsonify(ok=False, error='Not unlocked - enter the PIN on the Scorer page.'), 403
    payload = request.get_json(silent=True) or {}
    state = payload.get('state')
    if not isinstance(state, dict) or not isinstance(state.get('p'), list) or len(state['p']) < 2:
        return jsonify(ok=False, error='Nothing to save.'), 400
    data = json.dumps(state, separators=(',', ':'))
    if len(data) > 1_000_000:
        return jsonify(ok=False, error='Match record too large.'), 400
    info = scorer_summary(state)
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M')
    m = db.session.get(ScoredMatch, payload.get('id')) if isinstance(payload.get('id'), int) else None
    if m is None:
        m = ScoredMatch(created=stamp, data='{}', player1='', player2='')
        db.session.add(m)
    m.updated = stamp
    m.player1, m.player2 = (info['names'][0] or 'Player 1'), (info['names'][1] or 'Player 2')
    m.status = 'completed' if info['completed'] else 'in_progress'
    m.games_score, m.score_line, m.winner = info['games_score'], info['score_line'], info['winner']
    state['id'] = None          # the id lives in the table, not inside the record
    m.data = json.dumps(state, separators=(',', ':'))
    db.session.commit()
    return jsonify(ok=True, id=m.id)

@app.route('/scorer/view/<int:match_id>')
def scorer_view(match_id):
    m = db.get_or_404(ScoredMatch, match_id)
    state = json.loads(m.data)
    def mmss(ms):
        secs = max(0, int((ms or 0) // 1000))
        return f"{secs // 60:02d}:{secs % 60:02d}"
    games, total_ms = [], 0
    for g in state.get('games', []):
        ms = (g.get('t1') or g.get('t0') or 0) - (g.get('t0') or 0)
        total_ms += max(0, ms)
        cells = []
        for r in g.get('rallies', []):
            cell = ['', '']
            for ch in r.get('chips', []):
                side = ch.get('s')
                if side in (0, 1):
                    cell[side] = (cell[side] + ' ' + str(ch.get('t', ''))).strip()
            cells.append(cell)
        games.append({'n': g.get('n'), 'start': g.get('start', [0, 0]), 'score': g.get('score', [0, 0]),
                      'winner': g.get('winner'), 'time': mmss(ms), 'cells': cells})
    names = [p.get('name', '') for p in state.get('p', [{}, {}])]
    colours = [p.get('colour', '#334155') for p in state.get('p', [{}, {}])]
    colours = ['#94a3b8' if c.upper() == '#FFFFFF' else c for c in colours]
    view = {'names': names, 'colours': colours, 'target': state.get('target', 15), 'best_of': state.get('bestOf', 3),
            'games': games, 'totals': [sum(g['score'][i] for g in games) for i in (0, 1)], 'total_time': mmss(total_ms),
            'winner': m.winner, 'end_reason': state.get('endReason', '')}
    return render_template_string(TEMPLATE, active_tab='scorer_view', m=m, view=view)

@app.route('/scorer/delete/<int:match_id>', methods=['POST'])
def scorer_delete(match_id):
    if session.get('admin'):
        m = db.get_or_404(ScoredMatch, match_id)
        db.session.delete(m)
        db.session.commit()
    return redirect(url_for('scorer_list'))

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
