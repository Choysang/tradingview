/**
 * Beginner-friendly plain-Chinese translation layer for all system machine codes,
 * data source IDs, Windows scheduled task names, strategy identifiers, regime codes,
 * and implemented academic paper method cards.
 */

export const SOURCE_CN: Record<string, string> = {
  sina_all_a_market: '全A 5,500+ 实时大盘行情（新浪行情中心）',
  cninfo_announcements: '上市公司官方公告（巨潮资讯）',
  cls_telegraph: '财联社 7×24 实时财经快讯',
  sina_finance_724: '新浪财经全天候快讯',
  eastmoney_news_724: '东方财富实时快讯',
  ths_news_724: '同花顺个股快讯',
  sina: '新浪股票历史日线与行情',
  sina_ref: '新浪复权日线与板块成分',
  tencent: '腾讯实时盘口与指数行情',
  tencent_ref: '腾讯大盘指数行情',
  eastmoney_lhb_disclosure: '东方财富龙虎榜营业部席位',
  eastmoney_guba_comments: '东方财富股吧散户讨论热度（站点验证码限流）',
  eastmoney_fund_flow: '东方财富主力资金流向',
  sina_fund_flow: '新浪主力资金流向（备用通道）',
  eastmoney_calendar: '东方财富财经大事件日历',
  native_news_recorder: '全天候快讯本地采集归档',
  legacy_news_recorder: '旧版快讯历史归档（已停用）',
  legacy_recorder: '旧版盘中历史归档（已停用）',
  legacy_warehouse: '历史复权行情底库',
  legacy_calendar: '旧版事件日历归档',
  native_intraday_tencent: '盘中每分钟实时盘口录制',
  native_ext_eastmoney: '盘中指数与宽基资金快照',
  native_ext_tencent: '盘中宽基与期指实时快照',
  exchange_lists: '证券交易所官方上市名录',
  eastmoney_ref: '东方财富全市场股票名录',
  xinhua_finance: '新华财经（官方接口404已退役）',
};

export const ENDPOINT_CN: Record<string, string> = {
  hs_a_breadth: '全A 5,500+ 大盘涨跌广度',
  roll_list_web: '滚动财经电报',
  live_roll_724: '全天候实时快讯流',
  fast_news: '7×24 市场快讯',
  push_stock: '个股异动快讯推送',
  his_announcement_query: '上市公司法定公告',
  daily_list: '每日龙虎榜上榜名单',
  seat_buy: '龙虎榜买入前五营业部',
  seat_sell: '龙虎榜卖出前五营业部',
  fflow_daykline: '主力资金日度净流入',
  moneyflow_day: '主力资金日度净流入（备用）',
  qt_quote: '实时盘口与指数报价',
  hq_quote: '旧版实时报价（已切换）',
  kline_daily: '个股日K线行情',
  kline_day: '个股日K线行情',
  kline_minute: '盘中分钟级走势',
  minute_query: '分时成交采样',
  adj_kline: '前复权/后复权日K线',
  adj_factor: '分红除权复权因子',
  index_kline: '大盘核心指数日线',
  board_members: '行业与概念板块成分股',
  trends_minute: '盘中分时趋势快照',
  post_list_by_publish_time: '股吧发帖热度采样',
  financial_events: '宏观与财经日历',
  events_list: '财经事件列表',
  news_messages: '快讯消息流归档',
  bars: '历史日线数据',
  index_bars: '历史指数数据',
  evidence_files: '历史公告与席位文件',
  sse_stock_list: '上交所股票名录',
  szse_stock_list: '深交所股票名录（已由新浪/腾讯替代）',
  stock_list: '全市场股票名录（已由新浪/腾讯替代）',
  fortune_roll_json: '旧版滚动新闻（已退役）',
  intraday_quotes: '盘中快照',
  ext_quotes: '盘中扩展行情',
  hot_quotes: '热点行情快照',
  guba_samples: '股吧样本',
  alert_samples: '旧版告警样本',
};

export const TASK_CN: Record<string, string> = {
  Pulse3Api: '网站核心后台服务',
  Pulse3Caddy: '安全加密网页网关',
  Pulse3AllAMarket: '全A 5,500+ 实时大盘扫描（盘中每5分钟）',
  Pulse3IntradayRecord: '主板盘中每分钟行情录制',
  Pulse3ExtRecord: '宽基指数与股指期货实时录制',
  Pulse3NewsRecord: '全天候财经快讯实时抓取',
  Pulse3Tape: '盘中盘面异动提醒播报',
  Pulse3NexusIntel: '多渠道快讯核验与消息加减分',
  Pulse3NexusArena: '全量66套策略历史回测赛马与三周期进化',
  Pulse3RefdataDaily: '每日盘后复权行情与板块成分更新',
  Pulse3RefdataWeekly: '每周板块与股票名录核对',
  Pulse3Daily: '每日盘后全套选股榜单与复盘计算',
  Pulse3ForwardLog: '每日模拟实盘收益跟踪记账',
  Pulse3Weekly: '周末全量战法深度体检',
  Pulse3Jobs: '后台排队分析任务调度',
  Pulse3Patrol: '全天候定时巡检与自动修复',
  Pulse3E101PlanR: '开盘前短线计划复核',
  Pulse3E101PlanD0: '收盘前短线计划复核',
  Pulse3IntradayImport: '盘中行情归档入库',
  Pulse3NewsImport: '快讯数据归档入库',
};

export const RUNTIME_CN: Record<string, string> = {
  healthy: '运行正常',
  degraded: '偶发波动',
  unavailable: '暂时不可用',
  auth_required: '站点需验证已暂停',
  paused: '已暂停',
  unconfigured: '未启用',
  awaiting_first_poll: '等待首次采集',
};

export const FRESHNESS_CN: Record<string, string> = {
  current: '已更新至最新',
  not_expected: '休市待机中',
  stale: '等待补采更新',
  unknown: '尚未记录',
  empty: '暂无新内容',
};

export const REGIME_CN: Record<string, string> = {
  bull_mainline: '强势主升行情（积极进攻）',
  structural_rotation: '结构轮动行情（精选主线）',
  range_chop: '箱体震荡行情（高抛低吸）',
  defensive_bear: '防守避险行情（严控仓位）',
};

export const EVAL_SOURCE_CN: Record<string, string> = {
  empirical_backtest_gips_v1: '真实历史行情实证回测',
  unified_backtest_engine: '真实历史行情实证回测',
  ledger_calibrated_prior: '历史实验台账基准校准',
  unseeded: '等待首次回测',
};

export function plainSourceName(id: string): string {
  return SOURCE_CN[id] ?? id;
}

export function plainEndpointName(id: string): string {
  return ENDPOINT_CN[id] ?? id;
}

export function plainTaskName(name: string): string {
  return TASK_CN[name] ?? name;
}

export function plainRuntimeState(state: string): string {
  return RUNTIME_CN[state] ?? state;
}

export function plainFreshnessState(state: string): string {
  return FRESHNESS_CN[state] ?? state;
}

export function plainRegimeCode(code: string): string {
  return REGIME_CN[code] ?? code;
}

export function plainEvalSource(src: string): string {
  if (!src) return '真实历史回测';
  if (EVAL_SOURCE_CN[src]) return EVAL_SOURCE_CN[src];
  if (src.includes('horizon_empirical:short')) return '短线（5日）独立实证收益客观分权';
  if (src.includes('horizon_empirical:swing')) return '波段（15日）独立实证收益客观分权';
  if (src.includes('horizon_empirical:long')) return '长线（40日）独立实证收益客观分权';
  if (src.includes('horizon_empirical:composite')) return '短/波/长三周期独立实证收益融合分权';
  if (src.includes('empirical_backtest')) return '真实历史行情实证回测分权';
  if (src.includes('ledger_calibrated')) return '历史实验台账基准校准';
  return src;
}

export function plainActionText(act: string): string {
  if (act === 'manual_heal_triggered') return '已手动触发一键体检与自动修复';
  if (act.startsWith('auto_sync_sector_tags:')) return act.replace('auto_sync_sector_tags:', '已同步行业板块标签：').replace('inserted=', '新增 ').replace('updated=', '更新 ');
  if (act.startsWith('auto_reclaim_zombies:')) return act.replace('auto_reclaim_zombies:', '已自动清理卡死任务：');
  if (act.startsWith('auto_trigger_full_a')) return '已触发全A 5,500+ 实时大盘数据刷新';
  if (act.startsWith('auto_prewarm_workbench:')) return act.replace('auto_prewarm_workbench:', '已预加载重点个股报告：');
  return act;
}

export interface ImplementedPaperShowcaseItem {
  id: string;
  plainTitle: string;
  academicSource: string;
  painPointPlain: string;
  methodPlain: string;
  landedModule: string;
  landedStrategyCode: string;
  statusLabel: string;
  targetPath: string;
}

/**
 * Curated plain-Chinese mapping showing how top 2024–2026 academic papers & A-share quant game-theory
 * findings have been concretely implemented into live strategies, intraday execution, and risk guards.
 */
export const IMPLEMENTED_PAPER_SHOWCASE: ImplementedPaperShowcaseItem[] = [
  {
    id: 'quant-contagion',
    plainTitle: '情绪龙头与伴生股联动防带崩模型（反量化博弈）',
    academicSource: 'A股高频量化联动与崩盘传导研究（系统自研落地方案）',
    painPointPlain: '散户常买情绪龙头的“伴生跟风股”，龙头一炸板就被量化条件单几秒内一起砸崩，根本来不及跑。',
    methodPlain: '自动扫描全市场近20日同涨同跌紧密程度和跟跌放大倍数，实时盯紧龙头是否炸板或高位回落；龙头松动时立刻亮红灯劝退伴生股，龙头刚起势且伴生低位时才提示共振机会。',
    landedModule: '实时选股防带崩标签 + 市场总览量化联动雷达 + 策略竞技场实证战法',
    landedStrategyCode: 'quant_leader_companion_guard',
    statusLabel: '已上线实盘与预警',
    targetPath: '/market',
  },
  {
    id: 'etf-hardware',
    plainTitle: '宽基资金低位放量 × 科技硬件主升轮动模型',
    academicSource: 'A股近3年宽基放量实证研究（E102 专项沉淀）',
    painPointPlain: '大盘放量到底是“新一轮行情启动”还是“高位出货陷阱”？买什么板块弹性最大？',
    methodPlain: '实时监控7只核心宽基资金成交额与20日均线对比：若前期没大涨且低位放量，优先切入科技硬件前排龙头；若指数前期已大涨高位巨量，则亮灯防追高。',
    landedModule: '首页实时选股主线卡片 + 智能提醒规则 + 策略竞技场实证战法',
    landedStrategyCode: 'etf_surge_tech_hardware',
    statusLabel: '已上线实盘与提醒',
    targetPath: '/',
  },
  {
    id: 'intraday-t0',
    plainTitle: '盘中分时回踩承接与底仓做T降本引擎',
    academicSource: '人工智能顶会 2026（ArchetypeTrader）+ 经典做市保留价 + 流动性防破网',
    painPointPlain: '买了股票被套或震荡横盘，不知道盘中跌到哪能低吸、涨到哪该高抛，也不敢保证能赚回手续费。',
    methodPlain: '严格遵守A股当日买不可卖规则，用历史振幅和买卖费用自动算好每日低买价、高卖价和止损放弃线，并在个股页和策略赛马中同步实证检验。',
    landedModule: '个股工作台日内做T与网格方案 + 策略竞技场盘中战法',
    landedStrategyCode: 'intraday_vwap_pullback_t0',
    statusLabel: '已上线盘中执行',
    targetPath: '/evolution',
  },
  {
    id: 'jf2026-shield',
    plainTitle: '散户杠杆踩踏与暴涨暴跌防雷盾',
    academicSource: '国际金融顶刊 Journal of Finance（2026年8月）+ 流动性摩擦过滤',
    painPointPlain: '很多暴涨妖股看着诱人，但散户融资扎堆最容易突然连续大跌、卖都卖不出去。',
    methodPlain: '专门剔除近期单日暴涨冲刺、波动剧烈、散户扎堆和流动性差的“彩票股”，优选下尾最抗跌、交易顺畅的稳健标的。',
    landedModule: '每日多策略核心投票席位（震荡市与弱市自动加权）',
    landedStrategyCode: 'paper_icml2025_alphaqcm_tail',
    statusLabel: '已上线实盘选股',
    targetPath: '/evolution',
  },
  {
    id: 'ms2026-lot',
    plainTitle: 'A股“买一手门槛”高价趋势与低价反转分化法',
    academicSource: '管理科学顶刊 Management Science（2026年3月）',
    painPointPlain: '为什么同样是趋势追涨，高价股越涨越稳，低价股一追就被套？',
    methodPlain: 'A股最少买100股：高价股资金门槛高、多为机构主导，适合顺着20日趋势拿；低价股散户扎堆、短期涨多了容易回撤，反过来等回调低吸胜率更高。',
    landedModule: '每日多策略核心投票席位 + 策略竞技场实证对比',
    landedStrategyCode: 'paper_ms2025_lot_momentum',
    statusLabel: '已上线实盘选股',
    targetPath: '/evolution',
  },
  {
    id: 'jfqa2025-tow',
    plainTitle: '隔夜竞价与盘中走势“拔河”避雷法',
    academicSource: '金融定量顶刊 JFQA（2025）+ 经典隔夜日内拆分 + 游资席位识别',
    painPointPlain: '主力常在集合竞价悄悄拉高、盘中借机派发，普通人只看收盘涨跌幅根本分不清真强假强。',
    methodPlain: '把每日涨幅拆成“隔夜开盘涨跌”和“盘中实盘涨跌”，结合近20天放量上涨还是放量下跌的配合度，自动给游资一日游和散户接盘股减分。',
    landedModule: '每日多策略核心投票席位 + 个股盘口诊断',
    landedStrategyCode: 'paper_jfqa2025_micro_tug_of_war',
    statusLabel: '已上线实盘选股',
    targetPath: '/evolution',
  },
  {
    id: 'aaai2024-sector',
    plainTitle: '强势行业龙头带动低位中军补涨法',
    academicSource: '人工智能顶会 AAAI（2024）行业图谱 + NeurIPS（2025）消息观点融合',
    painPointPlain: '行业龙头涨停买不到，直接乱买同板块杂毛又怕踏空或踩坑。',
    methodPlain: '当一个行业前排龙头连续走强时，自动计算板块传导力度，筛选同板块内尚未透支、成交顺畅的中军股，再叠加上限±15%的突发利好利空温和加减分。',
    landedModule: '每日多策略核心投票席位 + 实时快讯加减分引擎',
    landedStrategyCode: 'paper_aaai2024_sector_hypergraph',
    statusLabel: '已上线实盘选股',
    targetPath: '/evolution',
  },
  {
    id: 'ijcai2026-regime',
    plainTitle: '看大盘冷暖自动切换攻守风格的智能管家',
    academicSource: '人工智能顶会 IJCAI（2026）离散市场状态路由',
    painPointPlain: '同一套选股公式在牛市大赚、到了震荡市或熊市就大幅回撤，不会自己变通。',
    methodPlain: '每天自动把大盘归类为“强势主升 / 结构轮动 / 箱体震荡 / 防守避险”四种状态，动态放大适合当前行情的战法话语权，并收紧弱市最高仓位建议。',
    landedModule: '自我进化总控自动调权引擎 + 大盘环境仓位闸门',
    landedStrategyCode: 'paper_ijcai2026_prism_vq_moe',
    statusLabel: '已上线自动调权',
    targetPath: '/evolution',
  },
  {
    id: 'kdd2026-ebm',
    plainTitle: '四维透明打分与防“纸上谈兵”质检门禁',
    academicSource: '数据挖掘顶会 KDD（2026）可解释模型与免过拟合评估',
    painPointPlain: '很多黑箱量化回测看着很美，一到实盘就失效，而且根本不知道为什么推荐这只票。',
    methodPlain: '把选股拆成趋势、筹码、流动性、量价四个明明白白的得分项，并用加噪微扰和排名稳定度双测试淘汰一碰就碎的伪规律。',
    landedModule: '65套策略竞技场五道质检门禁 + 自动挖掘候选筛查',
    landedStrategyCode: 'paper_kdd2026_alphaeval_rre',
    statusLabel: '已上线质检门禁',
    targetPath: '/evolution',
  },
  {
    id: 'aaai2026-cvar',
    plainTitle: '极端暴跌防线与多策略保底分仓保护',
    academicSource: '人工智能顶会 AAAI（2026）保守风控 + NeurIPS（2025）最坏情形保底混权',
    painPointPlain: '把所有钱押在单一“历史冠军”策略上，一旦市场风格突变就会亏得很惨。',
    methodPlain: '所有入选策略先按不同思路去重分组（相关性过高只留最强的一套），再用保守下界打分并强制保留分散底仓，守住极端行情的回撤底线。',
    landedModule: '策略竞技场去重分仓与净值风控闸门',
    landedStrategyCode: 'paper_aaai2026_metatrader_cvar',
    statusLabel: '已上线风控分仓',
    targetPath: '/evolution',
  },
];
