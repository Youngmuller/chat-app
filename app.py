import os
import secrets

from flask import Flask, redirect, render_template_string, request, session
from flask_socketio import SocketIO, emit, join_room, leave_room, rooms
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

url = os.getenv("DATABASE_URL")
if not url:
    if os.getenv("RENDER"):
        raise RuntimeError("Set DATABASE_URL in Render")
    url = "sqlite:///chat.db"  # used on your laptop
url = url.replace("postgresql://", "postgresql+psycopg://", 1)

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY") or secrets.token_hex(32),
    SQLALCHEMY_DATABASE_URI=url,
    SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
    SESSION_COOKIE_SAMESITE="Lax",
)
db = SQLAlchemy(app)
socketio = SocketIO(app, async_mode="threading")


class User(db.Model):
    name = db.Column(db.String(20), primary_key=True)
    password = db.Column(db.String(300), nullable=False)


class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    room = db.Column(db.String(60), index=True, nullable=False)
    sender = db.Column(db.String(20), nullable=False)
    text = db.Column(db.String(500), nullable=False)


with app.app_context():
    db.create_all()

STYLE = """<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Chat</title><style>
body{font-family:sans-serif;max-width:520px;margin:20px auto;padding:0 12px}
input,button{padding:10px;margin:4px 2px}
#messages{height:55vh;overflow-y:auto;border:1px solid #ccc;border-radius:8px;padding:10px}
</style>"""

LOGIN = STYLE + """<h2>Sign up or log in</h2><p>{{ error }}</p>
<form method="post">
<input name="name" placeholder="Username" pattern="[A-Za-z0-9_]{3,20}" title="3 to 20 letters, numbers or _" required>
<input name="password" type="password" placeholder="Password (8+ characters)" minlength="8" required>
<button name="action" value="login">Log in</button>
<button name="action" value="signup">Sign up</button>
</form>"""

CHAT = STYLE + """<p>Signed in as <b>{{ me }}</b> | <a href="/logout">Log out</a></p>
<input id="target" placeholder="Room or username" maxlength="20">
<button onclick="openChat('room')">Join room</button>
<button onclick="openChat('dm')">Private chat</button>
<h3 id="title"></h3><p id="notice"></p><div id="messages"></div>
<form id="form"><input id="text" placeholder="Message" maxlength="500" required><button>Send</button></form>
<script src="https://cdn.socket.io/4.8.1/socket.io.min.js"></script>
<script>
const socket = io(), $ = (id) => document.getElementById(id);
let current = {kind: "room", target: "general"};

function add(m) {
  const p = document.createElement("p");
  p.textContent = m.sender + ": " + m.text;
  $("messages").appendChild(p);
  $("messages").scrollTop = $("messages").scrollHeight;
}
function openChat(kind) {
  const target = $("target").value.trim();
  if (target) { current = {kind, target}; socket.emit("open", current); }
}
socket.on("connect", () => socket.emit("open", current));
socket.on("history", (data) => {
  $("title").textContent = data.title;
  $("notice").textContent = "";
  $("messages").replaceChildren();
  data.messages.forEach(add);
});
socket.on("message", add);
socket.on("notice", (text) => $("notice").textContent = text);
$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  socket.emit("send", {...current, text: $("text").value});
  $("text").value = "";
});
</script>"""


@app.route("/", methods=["GET", "POST"])
def home():
    error = ""
    if request.method == "POST":
        name = request.form.get("name", "").strip().lower()
        password = request.form.get("password", "")
        user = db.session.get(User, name)
        valid = 3 <= len(name) <= 20 and name.replace("_", "").isalnum() and len(password) >= 8
        if request.form.get("action") == "signup":
            if user or not valid:
                error = "That username is taken or the details are invalid."
            else:
                db.session.add(User(name=name, password=generate_password_hash(password)))
                db.session.commit()
                session["user"] = name
                return redirect("/")
        elif user and check_password_hash(user.password, password):
            session["user"] = name
            return redirect("/")
        else:
            error = "Wrong username or password."
    if "user" in session:
        return render_template_string(CHAT, me=session["user"])
    return render_template_string(LOGIN, error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


def room_key(data):
    """Build the room name on the server, so nobody can open another pair's private chat."""
    me = session.get("user")
    target = str(data.get("target", "")).strip().lower()[:20]
    if not me or not target:
        return None
    if data.get("kind") == "dm":
        if target == me or not db.session.get(User, target):
            return None
        return "dm:" + ":".join(sorted([me, target]))
    return "room:" + target


@socketio.on("connect")
def connect():
    if "user" not in session:
        return False
    join_room("user:" + session["user"])


@socketio.on("open")
def open_chat(data):
    key = room_key(data)
    if not key:
        emit("notice", "No such user.")
        return
    for old in rooms():
        if old.startswith(("room:", "dm:")):
            leave_room(old)
    join_room(key)
    recent = Message.query.filter_by(room=key).order_by(Message.id.desc()).limit(50).all()
    title = ("Private: " if key.startswith("dm:") else "Room: ") + data["target"].lower()
    emit("history", {"title": title, "messages": [{"sender": m.sender, "text": m.text} for m in reversed(recent)]})


@socketio.on("send")
def send(data):
    key = room_key(data)
    text = str(data.get("text", "")).strip()[:500]
    if not key or not text or key not in rooms():
        return
    me = session["user"]
    db.session.add(Message(room=key, sender=me, text=text))
    db.session.commit()
    emit("message", {"sender": me, "text": text}, to=key)
    if key.startswith("dm:"):
        emit("notice", f"New private message from {me}", to="user:" + data["target"].strip().lower())


if __name__ == "__main__":
    socketio.run(app, port=5000)