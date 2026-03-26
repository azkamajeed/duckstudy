from fastapi import FastAPI, HTTPException, Depends
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pymongo import MongoClient
from passlib.context import CryptContext
from jose import jwt, JWTError
from datetime import datetime, timedelta
import google.generativeai as genai
from bson import ObjectId
from fastapi.middleware.cors import CORSMiddleware
from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")


# ------------------------- CONFIG -------------------------
app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5500"],  # your frontend
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

client = MongoClient("mongodb+srv://tigershark:KrnqZ8hG0SU3gm37@marshaleagle.vvp72cn.mongodb.net/?appName=MarshalEagle")
db = client["ducktudy_db"]
questions_col = db["questions"]
users_col = db["users"]       # Stores username, password, quacks
chats_col = db["chats"]       # Stores user chat history
sessions_col = db["sessions"] # Stores user session info
notes_col = db["notes"]       # Stores sticky notes

SECRET_KEY = "YOUR_SECRET_KEY"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60
pwd_context = CryptContext(schemes=["bcrypt_sha256"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")

genai.configure(api_key="AIzaSyAj52qcEinmLkCysbW_wedZSIpKUYfRdf0")

# ------------------------- HELPERS -------------------------
def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)

def create_access_token(data: dict, expires_delta: timedelta = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

def get_current_user(token: str = Depends(oauth2_scheme)):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username = payload.get("sub")
        if username is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        user = users_col.find_one({"username": username})
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        return user
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

# ------------------------- AUTH -------------------------
@app.get("/me")
def get_me(token: str = Depends(oauth2_scheme)):
    return {
        "username": "test_user",
        "quacks": 10
    }
@app.post("/register")
def register(username: str, password: str):
    if users_col.find_one({"username": username}):
        raise HTTPException(status_code=400, detail="Username already exists")
    hashed_password = get_password_hash(password)
    users_col.insert_one({"username": username, "password": hashed_password, "quacks": 0})
    return {"message": "User registered successfully"}

@app.post("/token")
def login(form_data: OAuth2PasswordRequestForm = Depends()):
    user = users_col.find_one({"username": form_data.username})
    if not user or not verify_password(form_data.password, user["password"]):
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    access_token = create_access_token({"sub": user["username"]})
    return {"access_token": access_token, "token_type": "bearer"}

# ------------------------- CHAT -------------------------
@app.post("/chat")
def chat(message: str, user: dict = Depends(get_current_user)):
    model = genai.GenerativeModel("gemini-2.5-flash")

    response = model.generate_content(message)
    chats_col.update_one(
        {"username": user["username"]},
        {"$push": {"messages": {"message": message, "response": response.text, "timestamp": datetime.utcnow()}}},
        upsert=True
    )
    return {"response": response.text}

# ------------------------- QUESTION GENERATION -------------------------
@app.post("/generate-questions")
def generate_questions(
    topic: str = None,
    num_questions: int = 5,
    user: dict = Depends(get_current_user)
):
    
    model = genai.GenerativeModel("gemini-2.5-flash")

    if topic:
        text = topic
    else:
        chat_history = chats_col.find_one({"username": user["username"]})
        
        if not chat_history or "messages" not in chat_history:
            raise HTTPException(status_code=404, detail="No chat history found")

        text = " ".join([msg["response"] for msg in chat_history["messages"]])

    prompt = f"""
    Generate {num_questions} multiple choice questions from this text.

    STRICT RULES:
    - Return ONLY valid JSON
    - No explanation
    - Format exactly:

    [
      {{
        "question": "string",
        "options": ["A", "B", "C", "D"],
        "answer": "EXACT matching option text from options array"
      }}
    ]

    Text:
    {text}
    """

    response = model.generate_content(prompt)

    import json, re

    try:
        json_text = re.search(r"\[.*\]", response.text, re.DOTALL).group()
        questions = json.loads(json_text)
    except:
        print("AI RAW RESPONSE:", response.text)
        raise HTTPException(status_code=500, detail="AI response not valid JSON")

    clean_questions = []

    for q in questions:
        q_copy = q.copy()   # 🔥 prevent mutation
        q_copy["username"] = user["username"]
    
        result = questions_col.insert_one(q_copy)
    
        q_copy["_id"] = str(result.inserted_id)  # convert immediately
        clean_questions.append(q_copy)

    return {"questions": clean_questions}
@app.post("/answer-question")
def answer_question(question_id: str, user_answer: str, user: dict = Depends(get_current_user)):

    question = questions_col.find_one({"_id": ObjectId(question_id)})

    if not question:
        raise HTTPException(status_code=404, detail="Question not found")

    correct = question["answer"] == user_answer

    quacks = 5 if correct else 0

    users_col.update_one(
        {"username": user["username"]},
        {"$inc": {"quacks": quacks}}
    )

    return {
        "correct": correct,
        "correct_answer": question["answer"],
        "quacks_earned": quacks
    }

@app.get("/questions")
def get_questions(limit: int = 5, user: dict = Depends(get_current_user)):
    qs = list(
        questions_col
        .find({"username": user["username"]})
        .sort("_id", -1)   # newest first
        .limit(limit)
    )

    for q in qs:
        q["_id"] = str(q["_id"])

    return {"questions": list(reversed(qs))}  # keep order normal

# ------------------------- SESSIONS -------------------------
@app.post("/session/start")
def start_session(user: dict = Depends(get_current_user)):

    session = {
        "username": user["username"],
        "start_time": datetime.utcnow()
    }

    result = sessions_col.insert_one(session)

    return {
        "session_id": str(result.inserted_id)
    }

@app.post("/session/end")
def end_session(session_id: str, user: dict = Depends(get_current_user)):

    session = sessions_col.find_one({"_id": ObjectId(session_id)})

    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    end_time = datetime.utcnow()
    duration = (end_time - session["start_time"]).total_seconds()

    quacks = int(duration // 60)  # 1 quack per minute

    sessions_col.update_one(
        {"_id": ObjectId(session_id)},
        {"$set": {"end_time": end_time, "duration": duration}}
    )

    users_col.update_one(
        {"username": user["username"]},
        {"$inc": {"quacks": quacks}}
    )

    return {
        "duration_seconds": duration,
        "quacks_earned": quacks
    }

# ------------------------- STICKY NOTES -------------------------
@app.post("/generate-notes")
def generate_notes(
    focus: str,
    user: dict = Depends(get_current_user)
):
    
    # 1. Get chat history safely
    chat_history = chats_col.find_one({"username": user["username"]})

    if not chat_history or "messages" not in chat_history:
        raise HTTPException(status_code=404, detail="No chat history found")

    # 2. Clean message extraction (avoid crashes)
    text = " ".join(
        msg.get("response", "") for msg in chat_history.get("messages", [])
    )

    if not text.strip():
        raise HTTPException(status_code=400, detail="Chat history is empty")

    # 3. FIX MODEL NAME (IMPORTANT)
    model = genai.GenerativeModel("gemini-2.5-flash")

    # 4. Better prompt control
    prompt = f"""
You are an expert study assistant.

Task: Create high-quality study notes.

Rules:
- Focus ONLY on: {focus}
- Ignore unrelated chat content
- Do NOT use external knowledge
- Keep notes structured and clean

Format:
# Topic Overview
- Bullet points
- Key concepts
- Simple explanations

CHAT HISTORY:
{text}
"""

    # 5. Generate response safely
    try:
        response = model.generate_content(prompt)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gemini error: {str(e)}")

    # 6. Return structured output
    return {
        "focus": focus,
        "notes": response.text
    }
# ------------------------- PROGRESS BOARD -------------------------
@app.get("/progress")
def get_progress(user: dict = Depends(get_current_user)):

    user_data = users_col.find_one({"username": user["username"]})

    if not user_data:
        raise HTTPException(status_code=404, detail="User not found")

    return {
        "total_quacks": user_data.get("quacks", 0)
    }

@app.post("/progress")
def add_progress(data: dict, user: dict = Depends(get_current_user)):

    quacks = data.get("quacks", 0)

    users_col.update_one(
        {"username": user["username"]},
        {"$inc": {"quacks": quacks}},
        upsert=True
    )

    return {"message": "quacks updated"}

@app.get("/signup")
def signup():
    return {"message": "Signup page not created yet"}
