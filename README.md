# Crop Arbitrage Project - VS Code mein kaise chalayein

1. VS Code mein is folder (`crop_arbitrage`) ko open karo (File > Open Folder)
2. Terminal kholo (Ctrl + `) aur:
       pip install -r requirements.txt
       python main.py
3. ~3 minute baad `results/` folder mein sab tables, graphs, summary mil jayenge.

## Dashboard

Results ko Chrome par live dashboard ke roop mein kholne ke liye:

    python dashboard.py

Browser mein kholo:

    http://localhost:8000

## Files in results/
- table_model_comparison.csv  -> models ka RMSE/MAE/R2 (default vs tuned)  [Table for PPT]
- table_parameters.csv        -> best parameters har model ke        [Parameters]
- table_arbitrage_backtest.csv-> AI vs baseline profit
- arbitrage_recommendation_latest.csv -> kahan bechna hai
- graph_*.png                 -> PPT ke liye graphs
- progress_summary.txt        -> "kya implement, kya output, kitna progress"

## IMPORTANT
- Data abhi SYNTHETIC hai (demo ke liye). Real data ke liye Agmarknet se CSV download karke
  `real_prices.csv` naam se rakho (columns: date,crop,mandi,price,rain,temp)
  aur main.py mein `USE_REAL_CSV = True` karo.
- Madam ko saaf batana ki data synthetic hai jab tak real data na lagao.
# AgriArbitrage-AI-Based-Crop-Price-Prediction
machine-learning crop-price-prediction agriculture crop-arbitrage python random-forest gradient-boosting ridge-regression hyperparameter-tuning data-science scikit-learn farmer-profit-optimization
