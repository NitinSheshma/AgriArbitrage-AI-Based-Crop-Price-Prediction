import os
import requests
from dotenv import load_dotenv
from config import BASE_DIR

load_dotenv(BASE_DIR / ".env", override=True)

API_KEY = os.getenv("DATA_GOV_API_KEY")

URL = "https://api.data.gov.in/resource/9ef84268-d588-465a-a308-a864a43d0070"

if not API_KEY:
    print("ERROR: API key not loaded")
else:
    params = {
        "api-key": API_KEY,
        "format": "json",
        "limit": 5
    }

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        "Accept": "application/json"
    }

    try:
        print("Testing API with authorization...")

        response = requests.get(
            URL,
            params=params,
            headers=headers,
            timeout=(10, 90)
        )

        print("HTTP Status:", response.status_code)
        print("Response headers:", dict(response.headers))

        if response.ok:
            data = response.json()
            print("Total records:", data.get("total"))
            print("Records received:", len(data.get("records", [])))
            for r in data.get("records", [])[:3]:
                print(r.get("state"), "|", r.get("market"), "|", r.get("commodity"), "|", r.get("modal_price"))
            print("API CONNECTION SUCCESSFUL!")
        else:
            print("API Error (first 500 chars):", response.text[:500])

    except requests.exceptions.Timeout:
        print("ERROR: API request timed out")

    except requests.exceptions.RequestException as e:
        print("REQUEST ERROR:", str(e))