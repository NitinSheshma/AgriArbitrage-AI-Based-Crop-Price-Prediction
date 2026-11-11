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
├── results/
│   ├── arbitrage_backtest_daily.csv
│   ├── arbitrage_recommendation_latest.csv
│   ├── dataset_used.csv
│   ├── model_results_all.csv
│   ├── graph_actual_vs_predicted.png
│   ├── graph_arbitrage_profit.png
│   ├── graph_tuning_before_after.png
│   ├── progress_summary.txt
│   └── analysis CSV files
│
├── main.py
├── dashboard.py
├── README.md
├── requirements.txt
└── progress_summary.txt
```

## 💻 Installation and Execution

### Step 1: Clone the Repository

```bash
git clone https://github.com/NitinSheshma/AgriArbitrage-AI-Based-Crop-Price-Prediction.git
```

### Step 2: Open the Project

```bash
cd AgriArbitrage-AI-Based-Crop-Price-Prediction
```

### Step 3: Install Dependencies

```bash
pip install -r requirements.txt
```

### Step 4: Run the Main Project

```bash
python main.py
```

### Step 5: Run the Dashboard

```bash
python dashboard.py
```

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