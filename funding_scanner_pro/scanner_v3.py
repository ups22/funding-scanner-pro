# -*- coding: utf-8 -*- 

import asyncio
import ccxt.async_support as ccxt
import pandas as pd
import warnings
import os
import sys
import json
from datetime import datetime

# --- Библиотеки для Этапа 3 и 4 ---
import google.generativeai as genai
from dotenv import load_dotenv
import paho.mqtt.client as mqtt

warnings.filterwarnings("ignore", category=FutureWarning)
warnings.filterwarnings("ignore", category=UserWarning)

# --- КОНФИГУРАЦИЯ ---
EXCHANGE_IDS = ['binance', 'bybit', 'bitget', 'okx', 'gateio', 'kucoin', 'mexc']
QUOTE_CURRENCIES = ['USDT', 'USDC']
LOG_FILE_NAME = "scanner_v3.log"

# Пороги
GROSS_YIELD_THRESHOLD = 0.05
NET_YIELD_THRESHOLD = 0.1

# Настройки LLM и MQTT
TOP_N_OPPORTUNITIES = 3
MQTT_BROKER = "localhost"
MQTT_PORT = 1883
MQTT_TOPIC = "hummingbot/signals/funding_arb"

# --- ЭТАП 1: БЫСТРЫЙ ПОИСК ---
async def fetch_rates_for_exchange(exchange_id):
    exchange_class = getattr(ccxt, exchange_id)
    exchange = exchange_class()
    results = []
    try:
        if exchange.has['fetchFundingRates']:
            all_rates = await exchange.fetch_funding_rates()
            for symbol, rate_info in all_rates.items():
                if 'fundingRate' in rate_info and 'symbol' in rate_info:
                    quote_currency = rate_info['symbol'].split('/')[-1].split(':')[-1]
                    if quote_currency in QUOTE_CURRENCIES:
                        results.append({
                            "exchange": exchange_id,
                            "symbol": rate_info['symbol'],
                            "rate": float(rate_info['fundingRate'])
                        })
        else:
            print(f"[ПРЕДУПРЕЖДЕНИЕ] Биржа {exchange_id} не поддерживает 'fetchFundingRates'.")
    except Exception as e:
        print(f"[ОШИБКА] При обработке биржи {exchange_id}: {e}")
    finally:
        await exchange.close()
    return results

async def fetch_all_funding_rates():
    print("ЭТАП 1: Быстрое сканирование ставок финансирования...")
    tasks = [fetch_rates_for_exchange(eid) for eid in EXCHANGE_IDS]
    results_list_of_lists = await asyncio.gather(*tasks)
    all_funding_data = [item for sublist in results_list_of_lists for item in sublist]
    if not all_funding_data:
        return pd.DataFrame()
    return pd.DataFrame(all_funding_data)

def analyze_gross_opportunities(df):
    if df.empty:
        return pd.DataFrame()
    print("Анализ 'грязных' возможностей...")
    df['asset'] = df['symbol'].apply(lambda s: s.split('/')[0])
    arbitrage_opportunities = []
    grouped = df.groupby('asset')
    for asset, group in grouped:
        if len(group) >= 2:
            min_rate_row = group.loc[group['rate'].idxmin()]
            max_rate_row = group.loc[group['rate'].idxmax()]
            if min_rate_row['exchange'] != max_rate_row['exchange']:
                rate_difference = max_rate_row['rate'] - min_rate_row['rate']
                daily_yield_pct = rate_difference * 24 * 100
                if daily_yield_pct > GROSS_YIELD_THRESHOLD:
                    arbitrage_opportunities.append({
                        "asset": asset,
                        "long_exchange": min_rate_row['exchange'],
                        "long_symbol": min_rate_row['symbol'],
                        "long_rate": min_rate_row['rate'],
                        "short_exchange": max_rate_row['exchange'],
                        "short_symbol": max_rate_row['symbol'],
                        "short_rate": max_rate_row['rate'],
                        "gross_daily_yield_pct": daily_yield_pct
                    })
    if not arbitrage_opportunities:
        return pd.DataFrame()
    final_df = pd.DataFrame(arbitrage_opportunities)
    return final_df.sort_values(by="gross_daily_yield_pct", ascending=False)

# --- ЭТАП 2: ДЕТАЛЬНЫЙ АНАЛИЗ ---
async def fetch_market_details(opportunities_df):
    if opportunities_df.empty:
        return pd.DataFrame()
    print("ЭТАП 2: Детальный анализ комиссий и лимитов для кандидатов...")
    unique_exchanges = pd.unique(opportunities_df[['long_exchange', 'short_exchange']].values.ravel('K'))
    loaded_markets = {}
    async def load_markets_for_exchange(exchange_id):
        exchange_class = getattr(ccxt, exchange_id)
        exchange = exchange_class()
        try:
            await exchange.load_markets(True)
            loaded_markets[exchange_id] = exchange.markets
        except Exception as e:
            print(f"[ОШИБКА] Не удалось загрузить рынки для {exchange_id}: {e}")
        finally:
            await exchange.close()
    load_tasks = [load_markets_for_exchange(eid) for eid in unique_exchanges]
    await asyncio.gather(*load_tasks)
    net_opportunities = []
    for _, row in opportunities_df.iterrows():
        try:
            long_ex_id = row['long_exchange']
            short_ex_id = row['short_exchange']
            long_symbol = row['long_symbol']
            short_symbol = row['short_symbol']
            if long_ex_id not in loaded_markets or short_ex_id not in loaded_markets:
                continue
            long_market = loaded_markets[long_ex_id].get(long_symbol)
            short_market = loaded_markets[short_ex_id].get(short_symbol)
            if long_market and short_market:
                long_taker_fee = float(long_market.get('taker', 0.0005))
                short_taker_fee = float(short_market.get('taker', 0.0005))
                total_fee_pct = (long_taker_fee * 2 + short_taker_fee * 2) * 100
                net_daily_yield_pct = row['gross_daily_yield_pct'] - total_fee_pct
                if net_daily_yield_pct > NET_YIELD_THRESHOLD:
                    net_opp = row.to_dict()
                    net_opp['net_daily_yield_pct'] = net_daily_yield_pct
                    net_opp['total_fee_pct'] = total_fee_pct
                    net_opp['long_max_order_usd'] = long_market.get('limits', {}).get('cost', {}).get('max', float('inf'))
                    net_opp['short_max_order_usd'] = short_market.get('limits', {}).get('cost', {}).get('max', float('inf'))
                    net_opportunities.append(net_opp)
        except Exception as e:
            print(f"[ОШИБКА] При расчете чистой доходности для {row['asset']}: {e}")
    if not net_opportunities:
        return pd.DataFrame()
    final_df = pd.DataFrame(net_opportunities)
    return final_df.sort_values(by="net_daily_yield_pct", ascending=False)

# --- ЭТАП 3: ПРИНЯТИЕ РЕШЕНИЯ С ПОМОЩЬЮ LLM ---
async def get_llm_decision(net_opportunities_df):
    if net_opportunities_df.empty:
        return None
    print(f"ЭТАП 3: Отправка {min(len(net_opportunities_df), TOP_N_OPPORTUNITIES)} лучших вариантов в LLM для принятия решения...")
    top_candidates_df = net_opportunities_df.head(TOP_N_OPPORTUNITIES)
    candidates_json = top_candidates_df.to_json(orient='records', indent=4)
    prompt = f"""You are an expert quantitative analyst specializing in cryptocurrency arbitrage. 
Your task is to analyze the following funding rate arbitrage opportunities and select the single best one to execute.

Here are the top {len(top_candidates_df)} candidates in JSON format:
{candidates_json}

Analyze these options based on the following criteria:
1.  **Net Yield (`net_daily_yield_pct`):** Higher is better.
2.  **Exchange Reputation:** Prefer well-known, reliable exchanges (like binance, bybit) over smaller ones if the yield is comparable.
3.  **Order Size Limits (`long_max_order_usd`, `short_max_order_usd`):** Opportunities with defined, high limits are more reliable than those with `null` or `Infinity`.

Based on your analysis, provide your final decision in a single, clean JSON object with no other text or explanation. The JSON object must have two keys:
- `chosen_opportunity`: The full JSON object of the single opportunity you selected from the list.
- `reasoning`: A brief, one-sentence explanation for your choice.

Example of a valid response:
```json
{{
  "chosen_opportunity": {{
    "asset": "BTC",
    "long_exchange": "binance",
    "long_symbol": "BTC/USDT:USDT",
    "long_rate": 0.0001,
    "short_exchange": "bybit",
    "short_symbol": "BTC/USDT:USDT",
    "short_rate": 0.0002,
    "gross_daily_yield_pct": 0.24,
    "net_daily_yield_pct": 0.18,
    "total_fee_pct": 0.06,
    "long_max_order_usd": 1000000.0,
    "short_max_order_usd": 1000000.0
  }},
  "reasoning": "This opportunity offers the best balance of high net yield and reliable, high-liquidity exchanges."
}}
```

Your JSON response:
"""
    gemini_api_key = os.getenv("GEMINI_API_KEY")
    if not gemini_api_key:
        print("[ОШИБКА] GEMINI_API_KEY не найден в .env файле. Невозможно вызвать LLM.")
        return None
    try:
        print("Выполняю реальный вызов к Gemini API...")
        genai.configure(api_key=gemini_api_key)
        model = genai.GenerativeModel('models/gemini-1.5-flash-latest')
        safety_settings = {
            'HARM_CATEGORY_HARASSMENT': 'BLOCK_NONE',
            'HARM_CATEGORY_HATE_SPEECH': 'BLOCK_NONE',
            'HARM_CATEGORY_SEXUALLY_EXPLICIT': 'BLOCK_NONE',
            'HARM_CATEGORY_DANGEROUS_CONTENT': 'BLOCK_NONE',
        }
        response = model.generate_content(prompt, safety_settings=safety_settings)
        llm_response_text = response.text.strip()
        json_start = llm_response_text.find('{')
        json_end = llm_response_text.rfind('}') + 1
        if json_start == -1 or json_end == 0:
            raise ValueError(f"No JSON object found in the LLM response. Response was: {llm_response_text}")
        json_string = llm_response_text[json_start:json_end]
        decision = json.loads(json_string)
        print(f"LLM выбрала: {decision['chosen_opportunity']['asset']} с причиной: {decision['reasoning']}")
        return decision
    except Exception as e:
        print(f"[ОШИБКА] При вызове Gemini API: {e}")
        return None

# --- ЭТАП 4: ОТПРАВКА СИГНАЛА В HUMMINGBOT ---
def publish_to_mqtt(payload):
    if not payload:
        return
    print(f"ЭТАП 4: Публикация сигнала в MQTT топик '{MQTT_TOPIC}'...")
    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
        def on_connect(client, userdata, flags, rc):
            if rc == 0:
                print("Успешно подключился к MQTT брокеру.")
            else:
                print(f"Не удалось подключиться к MQTT, код возврата: {rc}")
        client.on_connect = on_connect
        client.connect(MQTT_BROKER, MQTT_PORT, 60)
        message = json.dumps(payload)
        client.loop_start()
        result = client.publish(MQTT_TOPIC, message)
        if result.rc == mqtt.MQTT_ERR_SUCCESS:
            print(f"Сообщение успешно отправлено в топик {MQTT_TOPIC}.")
        else:
            print(f"Не удалось отправить сообщение, код ошибки: {result.rc}")
        client.loop_stop()
        client.disconnect()
    except Exception as e:
        print(f"[ОШИБКА] Произошла ошибка при работе с MQTT: {e}")
        print(f"[ПОДСКАЗКА] Убедитесь, что у вас запущен MQTT брокер (например, Mosquitto) и его адрес ({MQTT_BROKER}) и порт ({MQTT_PORT}) верны.")

# --- ГЛАВНЫЙ КООРДИНАТОР ЛОГИКИ ---
async def main_logic():
    raw_rates_df = await fetch_all_funding_rates()
    gross_opportunities_df = analyze_gross_opportunities(raw_rates_df)
    if gross_opportunities_df.empty:
        print("Не найдено потенциально прибыльных возможностей на 1-м этапе.")
        return
    print("\n--- Кандидаты после Этапа 1 (грязная доходность) ---")
    pd.set_option('display.max_rows', None)
    pd.set_option('display.width', 120)
    pd.set_option('display.float_format', '{:.4f}'.format)
    print(gross_opportunities_df.to_string(index=False))
    print("----------------------------------------------------")
    net_opportunities_df = await fetch_market_details(gross_opportunities_df)
    if net_opportunities_df.empty:
        print("Не найдено прибыльных возможностей после учета комиссий (Этап 2).")
        return
    print("\n--- Финальные кандидаты после Этапа 2 (чистая доходность) ---")
    print(net_opportunities_df.to_string(index=False))
    print("-------------------------------------------------------------")
    final_decision = await get_llm_decision(net_opportunities_df)
    if final_decision:
        print("\n--- РЕШЕНИЕ LLM ---")
        print(f"Выбранный актив: {final_decision['chosen_opportunity']['asset']}")
        print(f"Причина: {final_decision['reasoning']}")
        print("--------------------")
        publish_to_mqtt(final_decision)

# --- ТОЧКА ВХОДА ---
if __name__ == "__main__":
    load_dotenv()
    LOG_FILE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), LOG_FILE_NAME)
    original_stdout = sys.stdout
    print(f"Весь вывод будет перенаправлен в файл {LOG_FILE_PATH}. Пожалуйста, подождите 30-40 секунд.")
    try:
        with open(LOG_FILE_PATH, 'w', encoding='utf-8') as log_file:
            sys.stdout = log_file
            sys.stderr = log_file
            asyncio.run(main_logic())
    except Exception as e:
        sys.stdout = original_stdout
        print(f"\nПроизошла критическая ошибка: {e}")
    finally:
        sys.stdout = original_stdout
        print(f"Выполнение завершено. Проверьте файл {LOG_FILE_PATH}.")