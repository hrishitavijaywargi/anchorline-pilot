import os, time, requests
key = os.environ["LLM_API_KEY"]
H = {"x-goog-api-key": key, "Content-Type": "application/json"}
r = requests.get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200", headers=H, timeout=30)
names = [m["name"].split("/")[-1] for m in r.json().get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])]
print("models:", names)
for m in ["gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-flash-lite-latest", "gemini-3-flash-preview"]:
    for label, gc in (("json+nothink", {"responseMimeType": "application/json", "thinkingConfig": {"thinkingBudget": 0}}), ("json", {"responseMimeType": "application/json"})):
        t = time.time()
        try:
            x = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent", headers=H, timeout=40,
                json={"contents": [{"parts": [{"text": 'Reply with JSON {"ok":true}'}]}], "generationConfig": gc})
            print(m, label, x.status_code, round(time.time() - t, 1), "s", x.text[:200].replace(key, "***").replace("\n", " "))
        except Exception as e:
            print(m, label, "EXC", type(e).__name__, round(time.time() - t, 1))
