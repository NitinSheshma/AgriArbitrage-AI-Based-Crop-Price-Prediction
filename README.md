# 🌾 AgriArbitrage – AI-Based Crop Price Prediction & Profit Optimization

### An AI-Based Multi-Model Architecture for Real-Time, Parameter-Optimized Crop Arbitrage and Post-Harvest Economics

AgriArbitrage is an AI-powered agricultural decision-support system designed to help farmers and agricultural traders identify profitable crop-selling opportunities across different mandis.

The system combines machine learning-based price forecasting, hyperparameter optimization, weather-related features, and cost analysis to recommend the most profitable mandi after considering transportation, storage, and spoilage expenses.

---

## 🎯 Problem Statement

Farmers often face difficulties in selecting the right mandi to sell their agricultural produce because of fluctuating market prices, transportation costs, storage expenses, and post-harvest losses.

AgriArbitrage addresses this problem by predicting future mandi prices and calculating potential profits to support better agricultural marketing decisions.

## 🚀 Key Objectives

- Predict future agricultural mandi prices using machine learning.
- Compare multiple regression models for price forecasting.
- Optimize model parameters using GridSearchCV.
- Analyze historical prices, seasonal patterns, and weather features.
- Calculate net profit after transportation, storage, and spoilage costs.
- Identify the most profitable mandi for selling agricultural produce.
- Use the dashboard and AgriBot in English, Punjabi, Hindi, Marathi, Bengali, or Tamil.

## 🧠 Machine Learning Models

The project implements and compares three machine learning regression models:

| Model | Purpose |
|---|---|
| Ridge Regression | Establishes a regularized linear prediction baseline. |
| Random Forest Regressor | Captures nonlinear patterns and relationships in market data. |
| Gradient Boosting Regressor | Improves predictions by learning from previous model errors. |

### Hyperparameter Optimization

GridSearchCV with TimeSeriesSplit is used to optimize model parameters while respecting the chronological order of time-series data.

Model performance is evaluated before and after tuning.

## ⚙️ Project Workflow

1. **Data Collection:** Uses synthetic mandi price and weather data, with support for real CSV data.
2. **Feature Engineering:** Creates lag features, rolling averages, seasonal features, and weather-related variables.
3. **Price Prediction:** Trains Ridge Regression, Random Forest, and Gradient Boosting models.
4. **Model Optimization:** Applies GridSearchCV and TimeSeriesSplit for parameter tuning.
5. **Arbitrage Analysis:** Calculates potential profit after transportation, storage, and spoilage costs to identify the best mandi.

## 🛠️ Technology Stack

- **Programming Language:** Python
- **Data Processing:** Pandas, NumPy
- **Machine Learning:** Scikit-learn
- **Data Visualization:** Matplotlib
- **Model Optimization:** GridSearchCV, TimeSeriesSplit
- **Development Environment:** Visual Studio Code
- **Dashboard:** Python-based dashboard

## 📊 Project Visualizations

The system generates visualizations to analyze prediction accuracy, model optimization, and agricultural arbitrage profitability.

### 1. Actual vs Predicted Prices

Compares actual mandi prices with machine learning model predictions.

### 2. Model Tuning – Before vs After

Demonstrates the impact of hyperparameter optimization on model performance.

### 3. Arbitrage Profit Analysis

Visualizes estimated profit opportunities after considering operational costs.

## 📁 Project Structure

```text
AgriArbitrage/
│
├── config.py                   # Crops, Punjab/sell mandis, OSRM/lookup distances, cost params
├── data_loader.py              # data.gov.in Agmarknet API loader + synthetic fallback
├── weather.py                  # Module 6: Weather Integration (Open-Meteo + importance)
├── price_prediction.py         # Module 1: Crop Price Prediction (1, 3, 7 days ahead)
├── mandi_comparison.py         # Module 2: Multi-Mandi Comparison
├── mandi_recommendation.py     # Module 3: Best Mandi Recommendation & backtest
├── best_time_to_sell.py        # Module 4: Best Time to Sell (days 1-7)
├── profit_calculator.py        # Module 5: Net Profit Calculation (shared formula)
├── main.py                     # End-to-end pipeline (--refresh flag supported)
├── dashboard.py                # Local web dashboard + AgriBot API (localhost:8000)
├── chat_engine.py              # Groq tool-calling assistant (AgriBot)
├── data/
│   ├── raw/                    # Raw Agmarknet JSON/CSV + weather/ cache
│   └── processed/              # Cleaned growing daily price history
├── results/                    # Output CSVs, graphs (.png), progress_summary.txt
├── .env.example                # API/Firebase web config template (no secrets)
├── requirements.txt
└── README.md
```

## 💻 Setup & Installation

### Step 1: Install Dependencies

```bash
pip install -r requirements.txt
```

### Step 2: Configure API Keys (`.env`)

Copy `.env.example` to `.env` and add your keys (never hardcode keys in source files):

```env
GROQ_API_KEY=your_groq_key_here
DATA_GOV_API_KEY=your_data_gov_in_key_here
FIREBASE_API_KEY=your_firebase_web_api_key
FIREBASE_AUTH_DOMAIN=your-project.firebaseapp.com
FIREBASE_PROJECT_ID=your-project-id
FIREBASE_APP_ID=your-firebase-web-app-id
GOOGLE_APPLICATION_CREDENTIALS=C:\path\outside\the\repository\firebase-admin.json
```

- **Data.gov.in Agmarknet API Key**: Register for a free account at <https://data.gov.in>, open the *Current Daily Price of Various Commodities from Various Markets (Mandi)* API resource (`9ef84268-d588-465a-a308-a864a43d0070`), and generate an API key. If `DATA_GOV_API_KEY` is missing or the API is unavailable, the pipeline falls back safely and labels rows `data_source = "synthetic"`.
- **Open-Meteo Weather**: Free historical and 7-day forecast weather data — no API key required.
- **Groq API Key**: Optional for the AgriBot chat assistant (<https://console.groq.com>).

### Step 3: Run the Pipeline

```bash
# Fetch and display only real Agmarknet observations (no synthetic fallback):
python main.py --refresh-live

# Run the historical model pipeline using cached data:
python main.py

# Refresh the model pipeline inputs and weather data:
python main.py --refresh
```

The Agmarknet current-daily-price API currently provides recent observations, not enough historical data to train reliable forecasts. After `--refresh-live`, the dashboard shows only verified market observations and hides historical/demo analytics. Forecasting becomes available only when sufficient real price history is available.

### Step 4: Start the Dashboard

```bash
python dashboard.py
```

Open **http://localhost:8000** in your browser.

The Best Mandi Recommendation section includes a per-quintal and editable batch-profit summary, a recent-price/three-day forecast chart, destination comparisons, and an itemized cost breakdown. These estimates use the pipeline's existing route and cost calculations; forecast intervals and probability-of-best estimates are not currently generated.

When fetched Agmarknet observations are available, the dashboard shows the live observation table and charts, followed by saved model and analysis charts from the last pipeline run. These sections are kept separate so saved metrics are not mistaken for live results. Use **Refresh Agmarknet** to fetch new real observations from the dashboard, or run `python main.py --refresh-live`. The button is restricted to local requests and has a 60-second cooldown; the displayed observation date shows how recent the fetched data is.

### Firebase sign-in

The dashboard requires authentication before serving its pages, data APIs, chat, refresh action, or result files. The login page supports Google, email/password sign-in and account creation, and phone-number verification by SMS. A successful Firebase sign-in is exchanged for a five-day, HttpOnly server session cookie. Signed-in users can keep a personal list of up to 20 crop/mandi pairs; these are stored locally in the ignored `data/user_watchlists.sqlite3` database and are isolated by Firebase user ID. The dashboard server listens on `127.0.0.1`; use HTTPS and a trusted reverse proxy before exposing it beyond the local computer.

1. In Firebase Console, create a project and register a **Web app**. Copy its API key, auth domain, project ID, and app ID into `.env` using the variable names above.
2. In **Authentication → Sign-in method**, enable Google, Email/Password, and Phone. Add `localhost` to **Authentication → Settings → Authorized domains**. Phone sign-in also requires Firebase's reCAPTCHA flow and may be subject to SMS quotas or billing.
3. Configure server-side Firebase Admin credentials. Set `GOOGLE_APPLICATION_CREDENTIALS` to a service-account JSON file stored outside this repository, or configure Google Application Default Credentials. Do not commit the service-account file or its private key.
4. Restart `python dashboard.py` and open <http://localhost:8000>. Firebase web settings alone are not sufficient: the server also needs Admin credentials to verify sign-ins and issue sessions.

## 📈 Expected Outputs

The project generates:

- Agricultural mandi price forecasts.
- Model comparison results.
- Before-and-after hyperparameter tuning analysis.
- Daily arbitrage backtesting results.
- Latest mandi profit recommendations.
- Graphical performance analysis.

Generated outputs are stored in the `results/` directory.

## 🔮 Future Scope

- Integration with live agricultural mandi price APIs.
- Real-time weather data integration.
- Support for multiple crops and agricultural markets.
- Interactive farmer-friendly dashboard.
- Improved forecasting using advanced machine learning and deep learning models.
- Deployment as a cloud-based agricultural decision-support platform.

## 👨‍💻 Author

**Nitin Sheshma**

B.Tech – Computer Science and Engineering

Lovely Professional University

GitHub: [NitinSheshma](https://github.com/NitinSheshma)

---

⭐ If you find this project interesting, consider giving the repository a star!

**Project:** AgriArbitrage – AI-Based Crop Price Prediction and Profit Optimization System.