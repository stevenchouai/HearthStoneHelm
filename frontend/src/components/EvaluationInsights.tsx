import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, Button, Col, Collapse, Empty, Row, Select, Space, Table, Tag, Tooltip, Typography } from 'antd';
import { ChartLineUp, Sparkle } from '@phosphor-icons/react';
import type {
  EvaluationBatchStatus,
  ManagedModelItem,
  PairedEvaluationReport,
  PairedMatchupStats,
  TrainingCurveMetricPoint,
  TrainingCurveRound,
  TrainingLearningCurve,
} from '../types';

const { Text } = Typography;
const count = (n: number | null | undefined) => (n == null ? '—' : n.toLocaleString('zh-CN'));
const winRate = (wins: number, games: number) => `${((100 * wins) / games).toFixed(1)}%`;
const interval = (values: [number | null, number | null]) =>
  values[0] == null || values[1] == null ? '—' : `${values[0].toFixed(1)}%–${values[1].toFixed(1)}%`;
const signed = (n: number) => `${n > 0 ? '+' : ''}${n.toFixed(1)}`;
const CHART_PADDING = { left: 48, right: 20, top: 16, bottom: 32 };

type MetricKey = 'pg_loss' | 'vf_loss' | 'entropy';

const METRIC_SERIES: Array<{ key: MetricKey; label: string; color: string }> = [
  { key: 'pg_loss', label: '策略损失', color: '#2563eb' },
  { key: 'vf_loss', label: '价值损失', color: '#10b981' },
  { key: 'entropy', label: '策略熵', color: '#f59e0b' },
];

function TrainingMetricsChart({ metrics }: { metrics: TrainingCurveMetricPoint[] }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [visibleKeys, setVisibleKeys] = useState<MetricKey[]>(['pg_loss', 'vf_loss', 'entropy']);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const validMetrics = useMemo(
    () =>
      metrics.filter(
        (m) =>
          Number.isFinite(m.round) &&
          Number.isFinite(m.pg_loss) &&
          Number.isFinite(m.vf_loss) &&
          Number.isFinite(m.entropy)
      ),
    [metrics]
  );

  const toggleSeries = (key: MetricKey) => {
    setVisibleKeys((prev) => {
      if (prev.includes(key)) {
        return prev.length > 1 ? prev.filter((k) => k !== key) : prev;
      }
      return [...prev, key];
    });
  };

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !validMetrics.length) return;
    const draw = () => {
      const { width, height } = canvas.getBoundingClientRect();
      if (!width || !height) return;
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      const ctx = canvas.getContext('2d');
      if (!ctx) return;

      const styles = getComputedStyle(canvas);
      const muted = styles.getPropertyValue('--hs-text-muted').trim() || '#7d8898';
      const grid = styles.getPropertyValue('--hs-shell-ring').trim() || 'rgba(148,163,184,0.22)';
      const accent = styles.getPropertyValue('--hs-accent').trim() || '#2563eb';

      const activeSeries = METRIC_SERIES.filter((s) => visibleKeys.includes(s.key)).map((s) =>
        s.key === 'pg_loss' ? { ...s, color: accent } : s
      );
      const allVals = validMetrics.flatMap((m) => activeSeries.map((s) => m[s.key]));
      const rawMin = Math.min(...allVals);
      const rawMax = Math.max(...allVals);
      const span = Math.max(0.05, rawMax - rawMin);
      const yMin = Math.max(0, rawMin - span * 0.12);
      const yMax = rawMax + span * 0.12;

      const plotW = width - CHART_PADDING.left - CHART_PADDING.right;
      const plotH = height - CHART_PADDING.top - CHART_PADDING.bottom;
      const maxIdx = Math.max(1, validMetrics.length - 1);
      const xOf = (idx: number) =>
        validMetrics.length === 1
          ? CHART_PADDING.left + plotW / 2
          : CHART_PADDING.left + (idx / maxIdx) * plotW;
      const yOf = (val: number) =>
        CHART_PADDING.top + (1 - (val - yMin) / Math.max(1e-6, yMax - yMin)) * plotH;

      ctx.scale(ratio, ratio);
      ctx.font = '11px system-ui, sans-serif';
      ctx.fillStyle = muted;
      ctx.strokeStyle = grid;
      ctx.lineWidth = 1;
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';

      for (let i = 0; i <= 4; i++) {
        const val = yMin + ((yMax - yMin) * i) / 4;
        const yy = yOf(val);
        ctx.beginPath();
        ctx.moveTo(CHART_PADDING.left, yy);
        ctx.lineTo(width - CHART_PADDING.right, yy);
        ctx.stroke();
        ctx.fillText(val.toFixed(2), CHART_PADDING.left - 8, yy);
      }

      ctx.textAlign = 'center';
      const tickIndices = Array.from(
        new Set([
          0,
          Math.round(maxIdx * 0.25),
          Math.round(maxIdx * 0.5),
          Math.round(maxIdx * 0.75),
          validMetrics.length - 1,
        ])
      );
      for (const idx of tickIndices) {
        const pt = validMetrics[idx];
        if (!pt) continue;
        ctx.fillText(`R${pt.round}`, xOf(idx), height - 12);
      }

      // Draw each active metric line
      for (const series of activeSeries) {
        ctx.strokeStyle = series.color;
        ctx.fillStyle = series.color;
        ctx.lineWidth = 2;
        ctx.lineJoin = 'round';
        ctx.beginPath();
        validMetrics.forEach((m, idx) => {
          const px = xOf(idx);
          const py = yOf(m[series.key]);
          if (idx === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        });
        ctx.stroke();

        // Subtle endpoint marker (or all points when sparse)
        const markIndices =
          validMetrics.length <= 12
            ? validMetrics.map((_, idx) => idx)
            : [0, validMetrics.length - 1];
        for (const idx of markIndices) {
          ctx.beginPath();
          ctx.arc(xOf(idx), yOf(validMetrics[idx][series.key]), 3, 0, Math.PI * 2);
          ctx.fill();
        }
      }

      // Hover vertical crosshair + highlighted dots
      if (hoverIdx != null && validMetrics[hoverIdx]) {
        const hx = xOf(hoverIdx);
        ctx.save();
        ctx.strokeStyle = muted;
        ctx.setLineDash([3, 3]);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(hx, CHART_PADDING.top);
        ctx.lineTo(hx, height - CHART_PADDING.bottom);
        ctx.stroke();
        ctx.restore();

        for (const series of activeSeries) {
          const hy = yOf(validMetrics[hoverIdx][series.key]);
          ctx.fillStyle = series.color;
          ctx.beginPath();
          ctx.arc(hx, hy, 4.5, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    };

    const observer = new ResizeObserver(draw);
    observer.observe(canvas);
    const themeObserver = new MutationObserver(draw);
    themeObserver.observe(document.documentElement, { attributes: true });
    draw();
    return () => {
      observer.disconnect();
      themeObserver.disconnect();
    };
  }, [validMetrics, visibleKeys, hoverIdx]);

  if (!validMetrics.length) {
    return (
      <div className="hs-eval-chart">
        <div className="hs-eval-chart-label">
          <Text strong style={{ fontSize: 13 }}>
            训练收敛曲线（Loss & 熵）
          </Text>
        </div>
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无轮次训练指标记录" />
      </div>
    );
  }

  const first = validMetrics[0];
  const last = validMetrics[validMetrics.length - 1];
  const hovered = hoverIdx != null ? validMetrics[hoverIdx] : null;

  return (
    <div className="hs-eval-chart">
      <div className="hs-eval-chart-label">
        <Text strong style={{ fontSize: 13 }}>
          训练收敛曲线（共 {validMetrics.length} 轮）
        </Text>
        <Text type="secondary" role="status" style={{ fontSize: 12 }}>
          {hovered
            ? `第 ${hovered.round} 轮 · 策略 ${hovered.pg_loss.toFixed(3)} · 价值 ${hovered.vf_loss.toFixed(3)} · 熵 ${hovered.entropy.toFixed(3)} · LR ${hovered.lr.toExponential(1)}`
            : `悬停曲线查看单轮指标`}
        </Text>
      </div>

      <div className="hs-eval-legend">
        {METRIC_SERIES.map((s) => {
          const on = visibleKeys.includes(s.key);
          const startV = first[s.key];
          const endV = last[s.key];
          return (
            <button
              key={s.key}
              type="button"
              className={`hs-eval-legend-chip ${on ? '' : 'is-off'}`}
              onClick={() => toggleSeries(s.key)}
            >
              <span className="hs-eval-legend-dot" style={{ background: s.color }} />
              <span>
                {s.label} {startV.toFixed(3)} → {endV.toFixed(3)}
              </span>
            </button>
          );
        })}
      </div>

      <canvas
        ref={canvasRef}
        role="img"
        aria-label="训练收敛曲线，横轴为训练轮次，纵轴为策略损失、价值损失与策略熵。"
        onPointerMove={(event) => {
          const bounds = event.currentTarget.getBoundingClientRect();
          const px = event.clientX - bounds.left - CHART_PADDING.left;
          const plotW = Math.max(1, bounds.width - CHART_PADDING.left - CHART_PADDING.right);
          const frac = Math.min(1, Math.max(0, px / plotW));
          const idx = Math.round(frac * Math.max(0, validMetrics.length - 1));
          setHoverIdx(idx);
        }}
        onPointerLeave={() => setHoverIdx(null)}
      />
      <Text type="secondary" className="hs-eval-axis-caption">
        训练轮次（R1 – R{last.round} · 累计 {count(last.cumulative_games)} 局）
      </Text>
    </div>
  );
}

interface WinRatePoint {
  round: number;
  cumulativeGames: number;
  kind: 'benchmark' | 'deep';
  report: PairedEvaluationReport;
}

function LearningCurveChart({
  rounds,
  gamesPerModel,
  headerExtra,
}: {
  rounds: TrainingCurveRound[];
  gamesPerModel: number;
  headerExtra?: React.ReactNode;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [highlightKey, setHighlightKey] = useState<string | null>(null);

  const benchmarkPoints = useMemo(
    () =>
      rounds.filter(
        (row) => row.benchmark?.valid_games === gamesPerModel && row.cumulative_games
      ),
    [rounds, gamesPerModel]
  );

  const deepPoints = useMemo(
    () =>
      rounds.filter(
        (row) => row.deep_benchmark && row.deep_benchmark.valid_games > 0 && row.cumulative_games
      ),
    [rounds]
  );

  const allHoverPoints = useMemo<WinRatePoint[]>(() => {
    const list: WinRatePoint[] = [];
    for (const row of benchmarkPoints) {
      list.push({
        round: row.round,
        cumulativeGames: row.cumulative_games!,
        kind: 'benchmark',
        report: row.benchmark!,
      });
    }
    for (const row of deepPoints) {
      list.push({
        round: row.round,
        cumulativeGames: row.cumulative_games!,
        kind: 'deep',
        report: row.deep_benchmark!,
      });
    }
    return list;
  }, [benchmarkPoints, deepPoints]);

  const maxGames = Math.max(1, ...rounds.map((row) => row.cumulative_games ?? 0));
  const selected = allHoverPoints.find((pt) => `${pt.kind}:${pt.round}` === highlightKey) || null;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !allHoverPoints.length) return;
    const draw = () => {
      const { width, height } = canvas.getBoundingClientRect();
      if (!width || !height) return;
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      const ctx = canvas.getContext('2d');
      if (!ctx) return;

      const colors = getComputedStyle(canvas);
      const accent = colors.getPropertyValue('--hs-accent').trim() || '#2563eb';
      const emerald = colors.getPropertyValue('--hs-emerald').trim() || '#10b981';
      const muted = colors.getPropertyValue('--hs-text-muted').trim() || '#7d8898';
      const grid = colors.getPropertyValue('--hs-shell-ring').trim() || '#9ba6b8';
      const textPrimary = colors.getPropertyValue('--hs-text-primary').trim() || '#0f172a';
      const cardBg = colors.getPropertyValue('--hs-card-bg').trim() || '#ffffff';

      const x = (games: number) =>
        CHART_PADDING.left + (games / maxGames) * (width - CHART_PADDING.left - CHART_PADDING.right);
      const y = (rate: number) =>
        CHART_PADDING.top + (1 - rate / 100) * (height - CHART_PADDING.top - CHART_PADDING.bottom);

      ctx.scale(ratio, ratio);
      ctx.font = '11px system-ui, sans-serif';
      ctx.fillStyle = muted;
      ctx.strokeStyle = grid;
      ctx.lineWidth = 1;
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';

      for (const rate of [0, 25, 50, 75, 100]) {
        ctx.setLineDash(rate === 50 ? [4, 4] : []);
        ctx.beginPath();
        ctx.moveTo(x(0), y(rate));
        ctx.lineTo(x(maxGames), y(rate));
        ctx.stroke();
        ctx.fillText(`${rate}%`, x(0) - 8, y(rate));
      }
      ctx.setLineDash([]);

      // Baseline origin dot at (0, 50%)
      ctx.fillStyle = muted;
      ctx.beginPath();
      ctx.arc(x(0), y(50), 3, 0, Math.PI * 2);
      ctx.fill();

      ctx.textAlign = 'center';
      const ticks = new Set([
        0,
        Math.round(maxGames * 0.25),
        Math.round(maxGames * 0.5),
        Math.round(maxGames * 0.75),
        maxGames,
      ]);
      ticks.forEach((games) => ctx.fillText(count(games), x(games), y(0) + 17));

      // 40-game benchmark CI band & line
      const band = benchmarkPoints.filter((row) => row.benchmark!.after_ci95.every((v) => v != null));
      ctx.fillStyle = accent;
      ctx.globalAlpha = 0.16;
      if (band.length > 1) {
        ctx.beginPath();
        band.forEach((row) => ctx.lineTo(x(row.cumulative_games!), y(row.benchmark!.after_ci95[1]!)));
        [...band].reverse().forEach((row) =>
          ctx.lineTo(x(row.cumulative_games!), y(row.benchmark!.after_ci95[0]!))
        );
        ctx.closePath();
        ctx.fill();
      } else if (band.length === 1) {
        const row = band[0];
        const top = y(row.benchmark!.after_ci95[1]!);
        ctx.fillRect(x(row.cumulative_games!) - 3, top, 6, y(row.benchmark!.after_ci95[0]!) - top);
      }
      ctx.globalAlpha = 1;

      if (benchmarkPoints.length > 0) {
        // Dashed reference segment from (0, 50%) to first benchmark point
        ctx.save();
        ctx.strokeStyle = accent;
        ctx.globalAlpha = 0.45;
        ctx.setLineDash([4, 4]);
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(x(0), y(50));
        ctx.lineTo(x(benchmarkPoints[0].cumulative_games!), y(benchmarkPoints[0].benchmark!.after_winrate));
        ctx.stroke();
        ctx.restore();

        ctx.strokeStyle = accent;
        ctx.lineWidth = 2;
        ctx.beginPath();
        benchmarkPoints.forEach((row, idx) => {
          const px = x(row.cumulative_games!);
          const py = y(row.benchmark!.after_winrate);
          if (idx === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        });
        ctx.stroke();

        ctx.fillStyle = accent;
        for (const row of benchmarkPoints) {
          const isHl = highlightKey === `benchmark:${row.round}`;
          ctx.beginPath();
          ctx.arc(x(row.cumulative_games!), y(row.benchmark!.after_winrate), isHl ? 6 : 4, 0, Math.PI * 2);
          ctx.fill();
        }
      }

      // Deep evaluation markers (e.g., 250-game / 500-game verification)
      for (const row of deepPoints) {
        const rep = row.deep_benchmark!;
        const px = x(row.cumulative_games!);
        const py = y(rep.after_winrate);
        const isHl = highlightKey === `deep:${row.round}`;

        // Connect dashed baseline guide if no 40-game points exist yet
        if (!benchmarkPoints.length) {
          ctx.save();
          ctx.strokeStyle = emerald;
          ctx.globalAlpha = 0.45;
          ctx.setLineDash([4, 4]);
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.moveTo(x(0), y(50));
          ctx.lineTo(px, py);
          ctx.stroke();
          ctx.restore();
        }

        // Vertical 95% CI whisker
        if (rep.after_ci95[0] != null && rep.after_ci95[1] != null) {
          const yTop = y(rep.after_ci95[1]);
          const yBot = y(rep.after_ci95[0]);
          ctx.save();
          ctx.strokeStyle = emerald;
          ctx.lineWidth = 2;
          ctx.globalAlpha = 0.72;
          ctx.beginPath();
          ctx.moveTo(px, yTop);
          ctx.lineTo(px, yBot);
          ctx.moveTo(px - 5, yTop);
          ctx.lineTo(px + 5, yTop);
          ctx.moveTo(px - 5, yBot);
          ctx.lineTo(px + 5, yBot);
          ctx.stroke();
          ctx.restore();
        }

        // Diamond marker
        const sz = isHl ? 7.5 : 6;
        ctx.save();
        ctx.fillStyle = emerald;
        ctx.strokeStyle = cardBg;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(px, py - sz);
        ctx.lineTo(px + sz, py);
        ctx.lineTo(px, py + sz);
        ctx.lineTo(px - sz, py);
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
        ctx.restore();

        // Crisp label next to marker (kept inside canvas bounds)
        const tagText = `${rep.valid_games}局 ${rep.after_winrate.toFixed(1)}%`;
        ctx.save();
        ctx.font = '600 11px system-ui, sans-serif';
        const tw = ctx.measureText(tagText).width + 10;
        const lx = px + 10 + tw > width - 6 ? px - tw - 10 : px + 10;
        const ly = Math.max(CHART_PADDING.top + 10, Math.min(height - CHART_PADDING.bottom - 14, py - 9));
        ctx.fillStyle = cardBg;
        ctx.strokeStyle = emerald;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.roundRect(lx, ly - 10, tw, 20, 6);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = textPrimary;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(tagText, lx + tw / 2, ly);
        ctx.restore();
      }
    };

    const observer = new ResizeObserver(draw);
    observer.observe(canvas);
    const themeObserver = new MutationObserver(draw);
    themeObserver.observe(document.documentElement, { attributes: true });
    draw();
    return () => {
      observer.disconnect();
      themeObserver.disconnect();
    };
  }, [benchmarkPoints, deepPoints, allHoverPoints.length, maxGames, highlightKey]);

  return (
    <div className="hs-eval-chart">
      <div className="hs-eval-chart-label">
        <Text strong style={{ fontSize: 13 }}>
          对基准胜率曲线
        </Text>
        {headerExtra}
      </div>

      <div className="hs-eval-legend" style={{ justifyContent: 'space-between' }}>
        <Space size={8} wrap>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11.5, color: 'var(--hs-text-secondary)' }}>
            <span className="hs-eval-legend-dot" style={{ background: 'var(--hs-accent)' }} />
            {gamesPerModel} 局基准点（含 95% 区间）
          </span>
          {deepPoints.length > 0 && (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11.5, color: 'var(--hs-text-secondary)' }}>
              <span className="hs-eval-legend-diamond" style={{ background: 'var(--hs-emerald)' }} />
              深度复核点
            </span>
          )}
        </Space>
        {selected && (
          <Text type="secondary" role="status" style={{ fontSize: 12 }}>
            第 {selected.round} 轮 · {selected.kind === 'deep' ? `${selected.report.valid_games} 局复核` : `${gamesPerModel} 局基准`} ·{' '}
            <strong>{selected.report.after_winrate.toFixed(1)}%</strong>（95% 区间 {interval(selected.report.after_ci95)}）
          </Text>
        )}
      </div>

      {!allHoverPoints.length ? (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="点击右上角「一键采样画曲线」，或在下方选择单轮评测"
          style={{ margin: '34px 0' }}
        />
      ) : (
        <>
          <canvas
            ref={canvasRef}
            role="img"
            aria-label="学习曲线，以累计训练对局数为横轴，评测胜率为纵轴。轮次数据见下表。"
            onPointerMove={(event) => {
              const bounds = event.currentTarget.getBoundingClientRect();
              const px = event.clientX - bounds.left - CHART_PADDING.left;
              const py = event.clientY - bounds.top - CHART_PADDING.top;
              const plotW = Math.max(1, bounds.width - CHART_PADDING.left - CHART_PADDING.right);
              const plotH = Math.max(1, bounds.height - CHART_PADDING.top - CHART_PADDING.bottom);
              let nearest: string | null = null;
              let bestDist = 26;
              for (const pt of allHoverPoints) {
                const dx = px - (pt.cumulativeGames / maxGames) * plotW;
                const dy = py - (1 - pt.report.after_winrate / 100) * plotH;
                const dist = Math.hypot(dx, dy);
                if (dist < bestDist) {
                  nearest = `${pt.kind}:${pt.round}`;
                  bestDist = dist;
                }
              }
              setHighlightKey(nearest);
            }}
            onPointerLeave={() => setHighlightKey(null)}
          />
          <Text type="secondary" className="hs-eval-axis-caption">
            累计训练对局数（虚线为起始基线 50%）
          </Text>
        </>
      )}
    </div>
  );
}

interface CurveProps {
  runs: ManagedModelItem[];
  runId: string;
  curve: TrainingLearningCurve | null;
  error: string;
  disabled: boolean;
  evalBatch?: EvaluationBatchStatus | null;
  startingBatch?: boolean;
  onRunChange: (id: string) => void;
  onCompare: (round: TrainingCurveRound, deep: boolean) => void;
  onStartCurveBatch?: (modelId: string, rounds?: number[]) => void;
  onInspectReport?: (report: PairedEvaluationReport) => void;
}

export function TrainingLearningCurvePanel({
  runs,
  runId,
  curve,
  error,
  disabled,
  evalBatch,
  startingBatch,
  onRunChange,
  onCompare,
  onStartCurveBatch,
  onInspectReport,
}: CurveProps) {
  const sampleRounds = curve?.sample_rounds || [];
  const pendingSampleRounds = curve?.pending_sample_rounds || [];
  const isBatchOnThisRun = Boolean(evalBatch && curve && evalBatch.run_model_id === curve.run_model_id);
  const benchmarkedCount = useMemo(
    () =>
      (curve?.rounds || []).filter(
        (r) => r.benchmark?.valid_games === curve?.games_per_model || Boolean(r.deep_benchmark)
      ).length,
    [curve]
  );

  const winRateHeaderAction = curve?.can_benchmark ? (
    isBatchOnThisRun && evalBatch ? (
      <Tag bordered={false} color="processing" style={{ margin: 0, fontWeight: 600 }}>
        采样中 {evalBatch.completed + 1}/{evalBatch.total} · 第 {evalBatch.current_round} 轮
      </Tag>
    ) : pendingSampleRounds.length > 0 && onStartCurveBatch ? (
      <Tooltip
        title={`依次评测第 ${pendingSampleRounds.join(' / ')} 轮（每轮 ${curve.games_per_model} 局，同种子对比基准），完成后连成完整胜率折线`}
      >
        <Button
          size="small"
          type="primary"
          ghost
          loading={startingBatch}
          disabled={disabled}
          icon={<Sparkle size={13} weight="fill" />}
          onClick={() => onStartCurveBatch(curve.run_model_id, pendingSampleRounds)}
        >
          {pendingSampleRounds.length === sampleRounds.length
            ? `一键采样画曲线 (${pendingSampleRounds.length} 轮)`
            : `补全剩余采样 (${pendingSampleRounds.length} 轮)`}
        </Button>
      </Tooltip>
    ) : sampleRounds.length > 0 ? (
      <Tag bordered={false} color="success" style={{ margin: 0 }}>
        已完成 {sampleRounds.length} 节点采样
      </Tag>
    ) : null
  ) : null;

  return (
    <section className="hs-bezel" aria-label="学习曲线">
      <div className="hs-bezel-inner hs-eval-curve">
        <div className="hs-eval-curve-heading">
          <div className="hs-eyebrow">
            <ChartLineUp size={16} weight="bold" style={{ color: 'var(--hs-accent)' }} />
            <span>训练收敛与胜率曲线</span>
          </div>
          <Select
            aria-label="选择训练记录"
            placeholder="选择训练记录"
            value={runId || undefined}
            disabled={disabled}
            options={runs.map((run) => ({ value: run.id, label: run.display_name }))}
            style={{ minWidth: 220, maxWidth: '100%' }}
            onChange={onRunChange}
          />
        </div>
        {error && <Alert type="error" showIcon message={error} />}
        {!runId && (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="完成一次训练后，可以在这里查看收敛曲线并评测各轮权重"
          />
        )}
        {runId && !curve && !error && <Text type="secondary">正在读取轮次和评测记录…</Text>}
        {curve && (
          <>
            <Text type="secondary" style={{ fontSize: 12.5 }}>
              基准 {curve.baseline_name || '未记录'} · 基准采样每模型 {curve.games_per_model} 局 ·
              沿用训练卡组与固定测试种子
            </Text>
            {!curve.can_benchmark && (
              <Alert
                showIcon
                type="info"
                message="绘制新的胜率测点需要本机起始权重和训练时的卡组记录。"
              />
            )}

            <Row gutter={[14, 14]}>
              <Col xs={24} xl={12}>
                <TrainingMetricsChart metrics={curve.metrics_history || []} />
              </Col>
              <Col xs={24} xl={12}>
                <LearningCurveChart
                  rounds={curve.rounds}
                  gamesPerModel={curve.games_per_model}
                  headerExtra={winRateHeaderAction}
                />
              </Col>
            </Row>

            <Collapse
              size="small"
              items={[
                {
                  key: 'rounds-table',
                  label: `查看各轮次权重明细与单轮评测（共 ${curve.rounds.length} 轮 · 已评测 ${benchmarkedCount} 轮）`,
                  children: (
                    <Table<TrainingCurveRound>
                      size="small"
                      rowKey="round"
                      dataSource={curve.rounds}
                      pagination={
                        curve.rounds.length > 10 ? { pageSize: 10, hideOnSinglePage: true } : false
                      }
                      scroll={{ x: 740 }}
                      columns={[
                        { title: '轮次', dataIndex: 'round', render: (n: number) => `第 ${n} 轮` },
                        { title: '本轮局数', dataIndex: 'games', align: 'right', render: count },
                        { title: '累计局数', dataIndex: 'cumulative_games', align: 'right', render: count },
                        {
                          title: '对基准胜率',
                          render: (_, row) => {
                            if (row.benchmark) {
                              const rate = `${row.benchmark.after_winrate.toFixed(1)}%`;
                              const baseText =
                                row.benchmark.valid_games === curve.games_per_model
                                  ? rate
                                  : `${rate}（${row.benchmark.valid_games}/${curve.games_per_model} 局）`;
                              if (row.deep_benchmark) {
                                return `${baseText} ｜ 复核 ${row.deep_benchmark.after_winrate.toFixed(1)}% (${row.deep_benchmark.valid_games} 局)`;
                              }
                              return baseText;
                            }
                            if (row.deep_benchmark) {
                              return `${row.deep_benchmark.after_winrate.toFixed(1)}%（复核 ${row.deep_benchmark.valid_games} 局）`;
                            }
                            return row.model_id ? '待评测' : '—';
                          },
                        },
                        {
                          title: '95% 区间',
                          render: (_, row) => {
                            const rep = row.deep_benchmark || row.benchmark;
                            return rep ? interval(rep.after_ci95) : '—';
                          },
                        },
                        {
                          title: '操作',
                          render: (_, row) => (
                            <Space size={4} wrap>
                              <Button
                                type="link"
                                size="small"
                                disabled={
                                  disabled ||
                                  !row.model_id ||
                                  (!curve.can_benchmark && !row.benchmark)
                                }
                                onClick={() => onCompare(row, false)}
                              >
                                {row.benchmark ? '查看基准评测' : '评测本轮'}
                              </Button>
                              {row.deep_benchmark && onInspectReport && (
                                <Button
                                  type="link"
                                  size="small"
                                  onClick={() => onInspectReport(row.deep_benchmark!)}
                                >
                                  查看复核报告
                                </Button>
                              )}
                              {row.model_id && row.model_id !== curve.run_model_id && (
                                <Button
                                  type="link"
                                  size="small"
                                  disabled={disabled}
                                  onClick={() => onCompare(row, true)}
                                >
                                  与最新模型比 · 500 局/模型
                                </Button>
                              )}
                              {!row.model_id && <Text type="secondary">权重文件缺失</Text>}
                            </Space>
                          ),
                        },
                      ]}
                    />
                  ),
                },
              ]}
            />
          </>
        )}
      </div>
    </section>
  );
}

function MatchupTable({ rows }: { rows: PairedMatchupStats[] }) {
  return (
    <Table<PairedMatchupStats>
      rowKey="deck"
      size="small"
      dataSource={rows}
      pagination={rows.length > 6 ? { pageSize: 6, hideOnSinglePage: true } : false}
      scroll={{ x: 420 }}
      columns={[
        { title: '卡组', dataIndex: 'deck' },
        { title: '有效配对局', dataIndex: 'games', align: 'right' },
        { title: '基线胜率', align: 'right', render: (_, row) => winRate(row.before_wins, row.games) },
        { title: '待测胜率', align: 'right', render: (_, row) => winRate(row.after_wins, row.games) },
        {
          title: '胜率差',
          align: 'right',
          render: (_, row) => `${signed((100 * (row.after_wins - row.before_wins)) / row.games)} pp`,
        },
      ]}
    />
  );
}

export function EvaluationReportDetails({ report }: { report: PairedEvaluationReport }) {
  const details = report.details;
  const delta = details?.delta_ci95;
  const reportRows = [
    { label: '基线', wins: report.before_wins, ci: report.before_ci95, stats: details?.before },
    { label: '待测', wins: report.after_wins, ci: report.after_ci95, stats: details?.after },
  ];
  return (
    <div className="hs-eval-report-details">
      <div className="hs-eval-data-grid">
        <div>
          <Text type="secondary">样本覆盖</Text>
          <strong>
            {report.valid_games} / {report.games_per_model} 局/模型
          </strong>
        </div>
        <div>
          <Text type="secondary">固定对手策略</Text>
          <strong>{report.before_model_name}</strong>
        </div>
        {details && (
          <div>
            <Text type="secondary">先后手均有效的种子</Text>
            <strong>
              {details.mirrored_seeds} / {report.games_per_model / 2}
            </strong>
          </div>
        )}
        {details && (
          <div>
            <Text type="secondary">胜率差 95% 区间 · 按种子</Text>
            <strong>
              {delta
                ? `${signed(delta[0])} 至 ${signed(delta[1])} pp`
                : details.valid_seeds < 10
                  ? '有效种子不足'
                  : '本批种子的净胜负一致'}
            </strong>
          </div>
        )}
      </div>
      <Table
        size="small"
        rowKey="label"
        pagination={false}
        dataSource={reportRows}
        scroll={{ x: 540 }}
        columns={[
          { title: '模型', dataIndex: 'label' },
          {
            title: '胜 / 平 / 负',
            render: (_, row) =>
              row.stats ? `${row.wins} / ${row.stats.draws} / ${row.stats.losses}` : `${row.wins} 胜`,
          },
          { title: '胜率 95% 区间', render: (_, row) => interval(row.ci) },
          {
            title: '异常 / 缺失局',
            render: (_, row) => (row.stats ? `${row.stats.errors} / ${row.stats.missing}` : '—'),
          },
          { title: '平均回合', render: (_, row) => row.stats?.avg_turns ?? '—' },
          {
            title: '决策耗时',
            render: (_, row) =>
              row.stats?.avg_decision_ms != null ? `${row.stats.avg_decision_ms} ms / 步` : '—',
          },
        ]}
      />
      {details && (
        <Collapse
          size="small"
          items={[
            { key: 'opponents', label: '按对手卡组', children: <MatchupTable rows={details.by_opponent} /> },
            { key: 'primary', label: '按主练卡组', children: <MatchupTable rows={details.by_primary} /> },
          ]}
        />
      )}
      <Text type="secondary">
        {report.device.toUpperCase()} · {report.primary_deck_label} · {report.opponent_label}
        {report.first_seed != null &&
          ` · 测试种子 ${report.first_seed}–${report.first_seed + report.games_per_model / 2 - 1}`}
      </Text>
    </div>
  );
}
