-- ==============================================================================
-- NIFTY Autonomous Trader — Supabase Database Schema
-- ==============================================================================
-- Run this script in the Supabase Dashboard -> SQL Editor to initialize all tables
-- for persistent cloud storage and synchronization with Render deployments.

-- 1. Market News & Sentiment Table
CREATE TABLE IF NOT EXISTS public.market_news (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    summary TEXT,
    source TEXT DEFAULT 'Market Wire',
    category TEXT DEFAULT 'MARKET_IMPACT',
    impact_type TEXT DEFAULT 'NEUTRAL',
    impact_score INTEGER DEFAULT 3,
    market_effect TEXT,
    is_important INTEGER DEFAULT 0,
    url TEXT,
    published_at TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_news_published ON public.market_news(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_supabase_news_impact ON public.market_news(impact_type);
CREATE INDEX IF NOT EXISTS idx_supabase_news_important ON public.market_news(is_important, published_at DESC);

-- 2. NSE Spot & Futures Telemetry Table (5-Minute Bars)
CREATE TABLE IF NOT EXISTS public.nse_spot_data (
    id BIGSERIAL PRIMARY KEY,
    timestamp_ist TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    spot_price NUMERIC(10, 2) NOT NULL,
    day_open NUMERIC(10, 2),
    day_high NUMERIC(10, 2),
    day_low NUMERIC(10, 2),
    day_close NUMERIC(10, 2),
    previous_close NUMERIC(10, 2),
    change_pts NUMERIC(10, 2),
    change_pct NUMERIC(6, 2),
    volume BIGINT DEFAULT 0,
    pdh NUMERIC(10, 2),
    pdl NUMERIC(10, 2),
    r1 NUMERIC(10, 2),
    r2 NUMERIC(10, 2),
    s1 NUMERIC(10, 2),
    s2 NUMERIC(10, 2),
    pivot NUMERIC(10, 2),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_spot_sym_time ON public.nse_spot_data(symbol, timestamp_ist DESC);

-- Safe migrations for Futures, Volume, Delta, and Open/Close VWAP columns
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS futures_price NUMERIC(10, 2) DEFAULT 0.0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS futures_open NUMERIC(10, 2) DEFAULT 0.0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS futures_high NUMERIC(10, 2) DEFAULT 0.0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS futures_low NUMERIC(10, 2) DEFAULT 0.0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS futures_close NUMERIC(10, 2) DEFAULT 0.0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS futures_volume BIGINT DEFAULT 0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS futures_basis NUMERIC(10, 2) DEFAULT 0.0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS futures_oi BIGINT DEFAULT 0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS delta NUMERIC(8, 4) DEFAULT 0.0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS vwap NUMERIC(10, 2) DEFAULT 0.0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS open_vwap NUMERIC(10, 2) DEFAULT 0.0;
ALTER TABLE public.nse_spot_data ADD COLUMN IF NOT EXISTS close_vwap NUMERIC(10, 2) DEFAULT 0.0;

-- 2B. Everyday Open & Closing VWAP + Spot/Futures/Volume/Delta Daily Summary
CREATE TABLE IF NOT EXISTS public.daily_vwap_summary (
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    spot_open NUMERIC(10, 2) DEFAULT 0.0,
    spot_high NUMERIC(10, 2) DEFAULT 0.0,
    spot_low NUMERIC(10, 2) DEFAULT 0.0,
    spot_close NUMERIC(10, 2) DEFAULT 0.0,
    spot_volume BIGINT DEFAULT 0,
    futures_open NUMERIC(10, 2) DEFAULT 0.0,
    futures_high NUMERIC(10, 2) DEFAULT 0.0,
    futures_low NUMERIC(10, 2) DEFAULT 0.0,
    futures_close NUMERIC(10, 2) DEFAULT 0.0,
    futures_volume BIGINT DEFAULT 0,
    futures_oi BIGINT DEFAULT 0,
    futures_basis NUMERIC(10, 2) DEFAULT 0.0,
    delta NUMERIC(8, 4) DEFAULT 0.0,
    open_vwap NUMERIC(10, 2) DEFAULT 0.0,
    close_vwap NUMERIC(10, 2) DEFAULT 0.0,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    PRIMARY KEY (date, symbol)
);

CREATE INDEX IF NOT EXISTS idx_supabase_daily_vwap_sym_date ON public.daily_vwap_summary(symbol, date DESC);

-- 3. Completed Paper Trades Table
CREATE TABLE IF NOT EXISTS public.paper_trades (
    trade_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    strike INTEGER NOT NULL,
    option_type VARCHAR(5) NOT NULL,
    lots INTEGER DEFAULT 1,
    qty INTEGER DEFAULT 65,
    entry_time TEXT NOT NULL,
    exit_time TEXT NOT NULL,
    entry_premium NUMERIC(10, 2) NOT NULL,
    exit_premium NUMERIC(10, 2) NOT NULL,
    exit_reason TEXT NOT NULL,
    gross_pnl NUMERIC(12, 2) NOT NULL,
    charges NUMERIC(10, 2) NOT NULL,
    net_pnl NUMERIC(12, 2) NOT NULL,
    pnl_pct NUMERIC(6, 2) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_trades_time ON public.paper_trades(entry_time DESC);

-- 4. Active Open Position State (Single active position tracked in real-time)
CREATE TABLE IF NOT EXISTS public.active_positions (
    id TEXT PRIMARY KEY DEFAULT 'CURRENT_ACTIVE_POSITION',
    trade_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    option_type VARCHAR(5) NOT NULL,
    strike INTEGER NOT NULL,
    lots INTEGER DEFAULT 1,
    qty INTEGER DEFAULT 65,
    entry_time TEXT NOT NULL,
    entry_spot NUMERIC(10, 2),
    entry_premium NUMERIC(10, 2) NOT NULL,
    current_premium NUMERIC(10, 2) NOT NULL,
    sl_price NUMERIC(10, 2) NOT NULL,
    target_price NUMERIC(10, 2) NOT NULL,
    mtm_pnl NUMERIC(12, 2) DEFAULT 0.0,
    status TEXT DEFAULT 'OPEN',
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- 5. Custom Level Triggers Table
CREATE TABLE IF NOT EXISTS public.level_triggers (
    trigger_id TEXT PRIMARY KEY,
    instrument TEXT NOT NULL,
    trigger_price NUMERIC(10, 2) NOT NULL,
    condition TEXT NOT NULL,
    option_type VARCHAR(5) NOT NULL,
    strike_mode TEXT DEFAULT 'ATM',
    sl_type TEXT DEFAULT 'POINTS',
    sl_val NUMERIC(10, 2) DEFAULT 20.0,
    target_type TEXT DEFAULT 'POINTS',
    target_val NUMERIC(10, 2) DEFAULT 40.0,
    lots INTEGER DEFAULT 1,
    status TEXT DEFAULT 'ARMED',
    created_at TEXT NOT NULL,
    triggered_at TEXT,
    executed_trade_id TEXT,
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_supabase_triggers_status ON public.level_triggers(status);

-- 6. AI Brain Reasoning History Table
CREATE TABLE IF NOT EXISTS public.brain_history (
    id BIGSERIAL PRIMARY KEY,
    timestamp TEXT NOT NULL,
    instrument TEXT NOT NULL,
    one_hour_bias TEXT,
    fifteen_minute_state TEXT,
    action TEXT,
    setup_status TEXT,
    market_context TEXT,
    reasoning JSONB,
    uncertainties JSONB,
    important_levels JSONB,
    confidence NUMERIC(4, 2),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- 7. High-Resolution Market Ticks Tables (Dedicated Per-Instrument Stores)
-- 7A. NIFTY 50 Dedicated Ticks Table
CREATE TABLE IF NOT EXISTS public.nifty_ticks (
    id BIGSERIAL PRIMARY KEY,
    timestamp_ist TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    symbol TEXT DEFAULT 'NIFTY',
    price NUMERIC(10, 2) NOT NULL,
    open NUMERIC(10, 2),
    high NUMERIC(10, 2),
    low NUMERIC(10, 2),
    close NUMERIC(10, 2),
    volume BIGINT DEFAULT 0,
    change_pts NUMERIC(10, 2) DEFAULT 0.0,
    change_pct NUMERIC(6, 2) DEFAULT 0.0,
    bid NUMERIC(10, 2) DEFAULT 0.0,
    ask NUMERIC(10, 2) DEFAULT 0.0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_nifty_ticks_time ON public.nifty_ticks(timestamp_ist DESC);
CREATE INDEX IF NOT EXISTS idx_supabase_nifty_ticks_created ON public.nifty_ticks(created_at DESC);

-- 7B. BANKNIFTY Dedicated Ticks Table
CREATE TABLE IF NOT EXISTS public.banknifty_ticks (
    id BIGSERIAL PRIMARY KEY,
    timestamp_ist TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    symbol TEXT DEFAULT 'BANKNIFTY',
    price NUMERIC(10, 2) NOT NULL,
    open NUMERIC(10, 2),
    high NUMERIC(10, 2),
    low NUMERIC(10, 2),
    close NUMERIC(10, 2),
    volume BIGINT DEFAULT 0,
    change_pts NUMERIC(10, 2) DEFAULT 0.0,
    change_pct NUMERIC(6, 2) DEFAULT 0.0,
    bid NUMERIC(10, 2) DEFAULT 0.0,
    ask NUMERIC(10, 2) DEFAULT 0.0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_bank_ticks_time ON public.banknifty_ticks(timestamp_ist DESC);
CREATE INDEX IF NOT EXISTS idx_supabase_bank_ticks_created ON public.banknifty_ticks(created_at DESC);

-- 7C. General / Global Market Ticks Table (e.g. GIFT NIFTY, INDIA VIX)
CREATE TABLE IF NOT EXISTS public.market_ticks (
    id BIGSERIAL PRIMARY KEY,
    timestamp_ist TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    price NUMERIC(10, 2) NOT NULL,
    open NUMERIC(10, 2),
    high NUMERIC(10, 2),
    low NUMERIC(10, 2),
    close NUMERIC(10, 2),
    volume BIGINT DEFAULT 0,
    change_pts NUMERIC(10, 2) DEFAULT 0.0,
    change_pct NUMERIC(6, 2) DEFAULT 0.0,
    bid NUMERIC(10, 2) DEFAULT 0.0,
    ask NUMERIC(10, 2) DEFAULT 0.0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_ticks_sym_time ON public.market_ticks(symbol, timestamp_ist DESC);
CREATE INDEX IF NOT EXISTS idx_supabase_ticks_created ON public.market_ticks(created_at DESC);

-- 8. NSE Option Chain Snapshots Table (Separate Dedicated Derivatives Store)
CREATE TABLE IF NOT EXISTS public.option_chain_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    timestamp_ist TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    symbol TEXT NOT NULL,
    expiry TEXT NOT NULL,
    spot_price NUMERIC(10, 2) NOT NULL,
    atm_strike NUMERIC(10, 2) NOT NULL,
    pcr NUMERIC(6, 2) NOT NULL,
    max_pain NUMERIC(10, 2),
    total_ce_oi BIGINT DEFAULT 0,
    total_pe_oi BIGINT DEFAULT 0,
    strikes_data JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_oc_sym_exp ON public.option_chain_snapshots(symbol, expiry, timestamp_ist DESC);
CREATE INDEX IF NOT EXISTS idx_supabase_oc_created ON public.option_chain_snapshots(created_at DESC);

-- 9. Cloud App Settings / Broker Credentials Table (Persists across Render deploys)
CREATE TABLE IF NOT EXISTS public.app_settings (
    setting_key TEXT PRIMARY KEY,
    setting_value JSONB NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- 10. Futures OHLC Bars (5m / 15m / 1d Futures candles with Volume, OI & VWAP)
CREATE TABLE IF NOT EXISTS public.futures_ohlc_bars (
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    bar_time_ist TEXT NOT NULL,
    bar_epoch BIGINT NOT NULL,
    open NUMERIC(10, 2) NOT NULL,
    high NUMERIC(10, 2) NOT NULL,
    low NUMERIC(10, 2) NOT NULL,
    close NUMERIC(10, 2) NOT NULL,
    volume BIGINT DEFAULT 0,
    oi BIGINT DEFAULT 0,
    vwap NUMERIC(10, 2) DEFAULT 0.0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    PRIMARY KEY (symbol, timeframe, bar_time_ist)
);

CREATE INDEX IF NOT EXISTS idx_supabase_fut_ohlc_sym_tf ON public.futures_ohlc_bars(symbol, timeframe, bar_epoch DESC);

-- 11. Daily CPR & Classic Pivot Levels
CREATE TABLE IF NOT EXISTS public.cpr_pivot_levels (
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    pivot NUMERIC(10, 2) NOT NULL,
    tc NUMERIC(10, 2) NOT NULL,
    bc NUMERIC(10, 2) NOT NULL,
    cpr_width NUMERIC(10, 2) DEFAULT 0.0,
    cpr_type TEXT DEFAULT 'AVERAGE',
    r1 NUMERIC(10, 2) DEFAULT 0.0,
    r2 NUMERIC(10, 2) DEFAULT 0.0,
    r3 NUMERIC(10, 2) DEFAULT 0.0,
    s1 NUMERIC(10, 2) DEFAULT 0.0,
    s2 NUMERIC(10, 2) DEFAULT 0.0,
    s3 NUMERIC(10, 2) DEFAULT 0.0,
    pdh NUMERIC(10, 2) DEFAULT 0.0,
    pdl NUMERIC(10, 2) DEFAULT 0.0,
    pdc NUMERIC(10, 2) DEFAULT 0.0,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    PRIMARY KEY (date, symbol)
);

CREATE INDEX IF NOT EXISTS idx_supabase_cpr_sym_date ON public.cpr_pivot_levels(symbol, date DESC);

-- 12. Dedicated OI Snapshots (Spot, Futures OI, Call/Put OI Walls, PCR, Buildup)
CREATE TABLE IF NOT EXISTS public.oi_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    timestamp_ist TEXT NOT NULL,
    symbol TEXT NOT NULL,
    expiry TEXT DEFAULT '',
    spot_price NUMERIC(10, 2) DEFAULT 0.0,
    futures_oi BIGINT DEFAULT 0,
    futures_oi_change_pct NUMERIC(8, 2) DEFAULT 0.0,
    futures_buildup TEXT DEFAULT '',
    total_ce_oi BIGINT DEFAULT 0,
    total_pe_oi BIGINT DEFAULT 0,
    pcr NUMERIC(6, 2) DEFAULT 0.0,
    max_call_oi_strike NUMERIC(10, 2) DEFAULT 0.0,
    max_put_oi_strike NUMERIC(10, 2) DEFAULT 0.0,
    max_pain NUMERIC(10, 2) DEFAULT 0.0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_oi_sym_time ON public.oi_snapshots(symbol, timestamp_ist DESC);

-- 13. Real Trade Logs (Live Broker Executions)
CREATE TABLE IF NOT EXISTS public.real_trade_logs (
    trade_id TEXT PRIMARY KEY,
    order_id TEXT DEFAULT '',
    broker TEXT DEFAULT 'DHAN',
    mode TEXT DEFAULT 'REAL',
    symbol TEXT NOT NULL,
    strike INTEGER DEFAULT 0,
    option_type VARCHAR(5) DEFAULT '',
    action VARCHAR(10) DEFAULT 'BUY',
    lots INTEGER DEFAULT 1,
    qty INTEGER DEFAULT 0,
    entry_time TEXT NOT NULL,
    exit_time TEXT DEFAULT '',
    entry_price NUMERIC(10, 2) DEFAULT 0.0,
    exit_price NUMERIC(10, 2) DEFAULT 0.0,
    exit_reason TEXT DEFAULT '',
    gross_pnl NUMERIC(12, 2) DEFAULT 0.0,
    charges NUMERIC(10, 2) DEFAULT 0.0,
    net_pnl NUMERIC(12, 2) DEFAULT 0.0,
    status TEXT DEFAULT 'OPEN',
    notes TEXT DEFAULT '',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_real_trades_time ON public.real_trade_logs(entry_time DESC);

-- 14. Daily Profit & Loss Summary (Paper & Real)
CREATE TABLE IF NOT EXISTS public.pnl_summary (
    date TEXT NOT NULL,
    mode TEXT NOT NULL,
    symbol TEXT NOT NULL,
    total_trades INTEGER DEFAULT 0,
    winning_trades INTEGER DEFAULT 0,
    losing_trades INTEGER DEFAULT 0,
    gross_pnl NUMERIC(12, 2) DEFAULT 0.0,
    total_charges NUMERIC(10, 2) DEFAULT 0.0,
    net_pnl NUMERIC(12, 2) DEFAULT 0.0,
    win_rate NUMERIC(6, 2) DEFAULT 0.0,
    max_drawdown NUMERIC(12, 2) DEFAULT 0.0,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    PRIMARY KEY (date, mode, symbol)
);

CREATE INDEX IF NOT EXISTS idx_supabase_pnl_date ON public.pnl_summary(date DESC, mode);

-- 15. Liquidity Radar Snapshots
CREATE TABLE IF NOT EXISTS public.liquidity_radar_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    timestamp_ist TEXT NOT NULL,
    symbol TEXT NOT NULL,
    spot_price NUMERIC(10, 2) DEFAULT 0.0,
    futures_price NUMERIC(10, 2) DEFAULT 0.0,
    verdict TEXT DEFAULT '',
    liquidity_score NUMERIC(8, 2) DEFAULT 0.0,
    sweep_zones JSONB DEFAULT '[]'::jsonb,
    payload JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_liq_radar_sym_time ON public.liquidity_radar_snapshots(symbol, timestamp_ist DESC);

-- 16. Reaction Zones
CREATE TABLE IF NOT EXISTS public.reaction_zones (
    zone_id TEXT PRIMARY KEY,
    timestamp_ist TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT DEFAULT '5m',
    zone_type TEXT NOT NULL,
    low_price NUMERIC(10, 2) NOT NULL,
    high_price NUMERIC(10, 2) NOT NULL,
    mid_price NUMERIC(10, 2) DEFAULT 0.0,
    strength NUMERIC(8, 2) DEFAULT 0.0,
    touch_count INTEGER DEFAULT 0,
    status TEXT DEFAULT 'ACTIVE',
    payload JSONB DEFAULT '{}'::jsonb,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_supabase_reaction_zones_sym ON public.reaction_zones(symbol, timeframe, status);

-- ==============================================================================
-- ROW LEVEL SECURITY (RLS) POLICIES
-- ==============================================================================
-- Enable RLS and grant service/anon roles full read/write for API access.
ALTER TABLE public.market_news ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.nse_spot_data ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.paper_trades ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.active_positions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.level_triggers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.brain_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.nifty_ticks ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.banknifty_ticks ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.market_ticks ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.option_chain_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.app_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.daily_vwap_summary ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.futures_ohlc_bars ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.cpr_pivot_levels ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.oi_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.real_trade_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.pnl_summary ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.liquidity_radar_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.reaction_zones ENABLE ROW LEVEL SECURITY;

-- Allow anon and service role to select, insert, update, and delete
DO $$
DECLARE
    tbl text;
BEGIN
    FOR tbl IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename IN (
        'market_news', 'nse_spot_data', 'daily_vwap_summary', 'paper_trades', 'active_positions', 'level_triggers', 'brain_history', 'nifty_ticks', 'banknifty_ticks', 'market_ticks', 'option_chain_snapshots', 'app_settings',
        'futures_ohlc_bars', 'cpr_pivot_levels', 'oi_snapshots', 'real_trade_logs', 'pnl_summary', 'liquidity_radar_snapshots', 'reaction_zones'
    )
    LOOP
        EXECUTE format('DROP POLICY IF EXISTS "Public access policy" ON public.%I', tbl);
        EXECUTE format('CREATE POLICY "Public access policy" ON public.%I FOR ALL USING (true) WITH CHECK (true)', tbl);
    END LOOP;
END $$;
