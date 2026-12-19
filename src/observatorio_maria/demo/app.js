// Demo da API da Maria: consome os endpoints reais servidos pela mesma app.
const API_ROOT = new URL('..', window.location.href);

const state = { conversations: [], current: null, sending: false, abort: null };
const $ = (id) => document.getElementById(id);

// --- HTTP --------------------------------------------------------------------

async function apiError(response) {
  const body = await response.json().catch(() => ({}));
  const detail = Array.isArray(body.detail)
    ? body.detail.map((d) => d.msg).join('; ')
    : body.detail || response.statusText;
  const error = new Error(detail);
  error.status = response.status;
  return error;
}

async function api(path, options = {}) {
  const response = await fetch(new URL(path, API_ROOT), {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (response.status === 204) return null;
  if (!response.ok) throw await apiError(response);
  return response.json();
}

// Lê uma resposta Server-Sent Events de um POST (EventSource só faz GET).
async function* streamEvents(path, payload, signal) {
  const response = await fetch(new URL(path, API_ROOT), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(payload),
    signal,
  });
  if (!response.ok) throw await apiError(response);

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    const frames = buffer.split(/\r?\n\r?\n/);
    buffer = frames.pop();
    for (const frame of frames) {
      let event = 'message';
      const data = [];
      for (const line of frame.split(/\r?\n/)) {
        if (line.startsWith(':')) continue; // comentário (keep-alive)
        if (line.startsWith('event:')) event = line.slice(6).trim();
        else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
      }
      if (data.length) yield { event, data: JSON.parse(data.join('\n')) };
    }
  }
}

// --- Renderização de blocos (o mesmo código serve ao chat e ao exemplo) -------

function el(tag, attrs = {}, text) {
  const node = document.createElement(tag);
  Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
  if (text !== undefined) node.textContent = text;
  return node;
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

const PALETTE = () => [1, 2, 3, 4, 5].map((i) => cssVar(`--chart-${i}`));

// Uma série: rótulo e unidade. Várias: só a unidade, se for a mesma em todas.
function chartYTitle(series) {
  if (series.length === 1) {
    const [{ label, unit }] = series;
    return unit ? `${label} (${unit})` : label;
  }
  const [{ unit }] = series;
  return unit && series.every((serie) => serie.unit === unit) ? unit : '';
}

const CHART_JS_TYPES = { area: 'line', donut: 'doughnut' };
const CATEGORY_HEIGHT = 28;
const HORIZONTAL_CHROME = 90;
const AXIS_LABEL_LENGTH = 16;

// Barras horizontais crescem com as categorias, para nenhum rótulo sumir.
function chartHeight(block, minimum) {
  if (block.orientation !== 'horizontal') return minimum;
  return Math.max(minimum, block.data.length * CATEGORY_HEIGHT + HORIZONTAL_CHROME);
}

// Rótulo longo em até duas linhas, para o eixo não cortar o texto em telas estreitas.
function wrapAxisLabel(label) {
  const text = String(label);
  if (text.length <= AXIS_LABEL_LENGTH) return text;
  const words = text.split(' ');
  let first = '';
  while (words.length > 1 && `${first} ${words[0]}`.trim().length <= AXIS_LABEL_LENGTH) {
    first = `${first} ${words.shift()}`.trim();
  }
  const rest = words.join(' ');
  const second = rest.length > AXIS_LABEL_LENGTH ? `${rest.slice(0, AXIS_LABEL_LENGTH - 1)}…` : rest;
  return first ? [first, second] : second;
}

// Parte de cada série no total da linha; valor nulo conta como zero.
function percentShare(block, row, key) {
  const total = block.series.reduce((sum, serie) => sum + (row[serie.key] ?? 0), 0);
  return total ? ((row[key] ?? 0) / total) * 100 : 0;
}

function percentTooltip(block, context) {
  const { key, label } = block.series[context.datasetIndex];
  const absolute = block.data[context.dataIndex][key];
  const share = context.raw.toLocaleString('pt-BR', { maximumFractionDigits: 1 });
  return `${label}: ${share}% (${absolute?.toLocaleString('pt-BR') ?? 'sem dado'})`;
}

function chartConfig(block, { text, grid }) {
  const percent = block.stacking === 'percent';
  const stacked = Boolean(block.stacking);
  const horizontal = block.orientation === 'horizontal';
  const valueTitle = percent ? 'Participação (%)' : chartYTitle(block.series);
  const colors = PALETTE();
  const labels = block.data.map((row) => row[block.x.key]);
  const isPie = block.chart_type === 'pie' || block.chart_type === 'donut';
  const seriesValues = (serie) => {
    if (block.chart_type === 'scatter') return block.data.map((row) => ({ x: row[block.x.key], y: row[serie.key] }));
    if (percent) return block.data.map((row) => percentShare(block, row, serie.key));
    return block.data.map((row) => row[serie.key]);
  };
  const datasets = block.series.map((serie, i) => ({
    label: serie.unit ? `${serie.label} (${serie.unit})` : serie.label,
    data: seriesValues(serie),
    backgroundColor: isPie ? labels.map((_, j) => colors[j % colors.length]) : colors[i % colors.length],
    borderColor: colors[i % colors.length],
    fill: block.chart_type === 'area',
    tension: 0.25,
  }));
  const categoryAxis = {
    stacked,
    title: { display: true, text: block.x.label, color: text },
    ticks: {
      color: text,
      autoSkip: !horizontal,
      ...(horizontal ? { callback: (_, index) => wrapAxisLabel(labels[index]) } : {}),
    },
    grid: { color: grid },
  };
  const valueAxis = {
    stacked,
    ...(percent ? { min: 0, max: 100 } : {}),
    title: { display: Boolean(valueTitle), text: valueTitle, color: text },
    ticks: { color: text, ...(percent ? { callback: (value) => `${value}%` } : {}) },
    grid: { color: grid },
  };
  return {
    type: CHART_JS_TYPES[block.chart_type] ?? block.chart_type,
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      indexAxis: horizontal ? 'y' : 'x',
      plugins: {
        legend: { labels: { color: text } },
        ...(percent ? { tooltip: { callbacks: { label: (context) => percentTooltip(block, context) } } } : {}),
      },
      scales: isPie
        ? {}
        : horizontal
          ? { x: valueAxis, y: categoryAxis }
          : { x: categoryAxis, y: valueAxis },
    },
  };
}

function truncationText(block, count) {
  // Num gráfico agrupado, os registros não são as linhas do resultado.
  if (block.group) return 'Mostrando só parte dos dados: o resultado foi cortado pelo limite da consulta.';
  return `Mostrando só as primeiras ${count} linhas: o resultado foi cortado pelo limite da consulta.`;
}

function truncationNotice(block, count) {
  return block.truncated ? el('p', { class: 'block-notice' }, truncationText(block, count)) : null;
}

// --- Ranking de pesquisadores ------------------------------------------------

const EVIDENCE_TYPES = {
  ARTICLE: ['artigo', 'artigos'],
  BOOK: ['livro', 'livros'],
  BOOK_CHAPTER: ['capítulo', 'capítulos'],
  PATENT: ['patente', 'patentes'],
  SOFTWARE: ['software', 'softwares'],
  PARTICIPATION_EVENT: ['evento', 'eventos'],
  AREA_SPECIALTY: ['área de atuação', 'áreas de atuação'],
};

function evidenceTypeLabel(type, count = 1) {
  const labels = EVIDENCE_TYPES[type];
  if (!labels) return type.toLowerCase();
  return count === 1 ? labels[0] : labels[1];
}

function plural(count, singular, pluralForm) {
  return `${count.toLocaleString('pt-BR')} ${count === 1 ? singular : pluralForm}`;
}

function rankingNotice(block) {
  const ranking = block.ranking;
  if (!ranking) return null;
  const shown = (block.researchers || []).length;
  const total = block.total || shown;
  const node = el('div', { class: 'ranking-notice', role: 'note' });
  const found = plural(total, 'pesquisador encontrado', 'pesquisadores encontrados');
  const top = shown === 1 ? 'o mais relevante' : `os ${shown} mais relevantes`;
  const scope = total > shown ? `${top} de ${found}` : found;
  node.append(el('strong', {}, `Ordenados por relevância de “${ranking.term}”: ${scope}.`));
  if ((ranking.fields || []).length) {
    node.append(el('p', {}, `A ordem considera só estes campos: ${ranking.fields.join('; ')}.`));
  }
  let limits = 'Qualis, citações e índice h não entram na ordem.';
  if (ranking.data_as_of) {
    limits += ` Dados de ${new Date(ranking.data_as_of).toLocaleDateString('pt-BR')}.`;
  }
  node.append(el('p', {}, limits));
  return node;
}

function evidenceSection(evidence) {
  if (!evidence) return null;
  const node = el('div', { class: 'card-evidence' });
  const total = evidence.total || 0;
  let summary;
  if (total > 0) {
    const parts = Object.entries(evidence.by_type || {})
      .sort((a, b) => b[1] - a[1])
      .map(([type, count]) => plural(count, evidenceTypeLabel(type, 1), evidenceTypeLabel(type, 2)));
    summary = `${plural(total, 'produção sobre o tema', 'produções sobre o tema')}`;
    if (parts.length > 1) summary += ` (${parts.join(', ')})`;
  } else {
    summary = 'Nenhuma produção sobre o tema: aparece pelo resumo do currículo.';
  }
  node.append(el('div', { class: 'card-evidence-summary' }, summary));
  const items = evidence.items || [];
  if (items.length) {
    const list = el('ul', { class: 'card-evidence-list' });
    items.forEach((item) => {
      const li = el('li');
      if (item.type === 'PROFILE') {
        li.append(el('span', { class: 'badge badge-accent' }, 'Resumo do currículo'));
      } else {
        li.append(el('span', { class: 'badge' }, evidenceTypeLabel(item.type)));
        li.append(document.createTextNode(` ${item.title || 'Sem título'}`));
        if (item.year) li.append(el('span', { class: 'muted' }, ` · ${item.year}`));
      }
      list.append(li);
    });
    node.append(list);
  }
  return node;
}

function originText(origin) {
  const parts = [`Fonte: ${origin.sources.join(' e ')}`, origin.description];
  parts.push(`consultado em ${new Date(origin.queried_at).toLocaleDateString('pt-BR')}`);
  if (origin.coverage) {
    const { found, keys } = origin.coverage;
    parts.push(`${found.toLocaleString('pt-BR')} de ${keys.toLocaleString('pt-BR')} encontrados`);
  }
  return parts.join(' · ');
}

function originFooter(origin) {
  return origin ? el('p', { class: 'block-notice' }, originText(origin)) : null;
}

// --- Exportação ------------------------------------------------------------------

function saveFile(blob, title, extension) {
  const slug = title.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
  const link = el('a', { href: URL.createObjectURL(blob), download: `${slug || 'maria'}.${extension}` });
  link.click();
  URL.revokeObjectURL(link.href);
}

function csvCell(value) {
  if (value === null || value === undefined) return '';
  if (typeof value === 'number') return String(value).replace('.', ',');
  let text = String(value);
  // Dados de terceiros: não podem virar fórmula ao abrir na planilha.
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[;"\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

function toCsv(columns, rows, block, count) {
  const lines = [
    columns.map((column) => csvCell(column.label)).join(';'),
    ...rows.map((row) => columns.map((column) => csvCell(row[column.key])).join(';')),
    '',
    csvCell(block.title ?? ''),
  ];
  if (block.truncated) lines.push(csvCell(truncationText(block, count)));
  if (block.origin) lines.push(csvCell(originText(block.origin)));
  return `\ufeff${lines.join('\r\n')}\r\n`;
}

function saveCsv(columns, rows, block) {
  const csv = toCsv(columns, rows, block, rows.length);
  saveFile(new Blob([csv], { type: 'text/csv;charset=utf-8' }), block.title ?? 'tabela', 'csv');
}

function wrapText(context, text, width) {
  const lines = [];
  let line = '';
  text.split(' ').forEach((word) => {
    const candidate = line ? `${line} ${word}` : word;
    if (context.measureText(candidate).width > width && line) {
      lines.push(line);
      line = word;
    } else {
      line = candidate;
    }
  });
  if (line) lines.push(line);
  return lines;
}

// Redesenha com o tema claro: o canvas da tela é transparente e usa as cores do tema.
function chartPng(block) {
  const width = 960;
  const height = chartHeight(block, 480);
  const margin = 24;
  const canvas = el('canvas', { width, height });
  const config = chartConfig(block, { text: '#344054', grid: '#e4e7ec' });
  config.options = { ...config.options, responsive: false, animation: false, devicePixelRatio: 1 };
  const chart = new Chart(canvas, config);

  const out = el('canvas', { width: width + margin * 2 });
  const context = out.getContext('2d');
  context.font = 'bold 20px sans-serif';
  const title = wrapText(context, block.title, width);
  context.font = '14px sans-serif';
  const notes = [block.truncated ? truncationText(block, block.data.length) : '', block.origin ? originText(block.origin) : '']
    .filter(Boolean)
    .flatMap((note) => wrapText(context, note, width));
  const top = margin + title.length * 26 + 8;
  out.height = top + height + notes.length * 20 + margin;

  context.fillStyle = '#ffffff';
  context.fillRect(0, 0, out.width, out.height);
  context.fillStyle = '#101828';
  context.font = 'bold 20px sans-serif';
  title.forEach((line, i) => context.fillText(line, margin, margin + 18 + i * 26));
  context.drawImage(canvas, margin, top, width, height);
  context.fillStyle = '#475467';
  context.font = '14px sans-serif';
  notes.forEach((line, i) => context.fillText(line, margin, top + height + 18 + i * 20));
  chart.destroy();
  out.toBlob((blob) => saveFile(blob, block.title, 'png'));
}

function exportActions(actions) {
  const bar = el('div', { class: 'block-actions' });
  actions.forEach(([label, run]) => {
    const button = el('button', { class: 'block-action', type: 'button' }, label);
    button.addEventListener('click', run);
    bar.append(button);
  });
  return bar;
}

async function copyMessage(message, button) {
  const text = message.content.filter((block) => block.type === 'text').map((block) => block.text).join('\n\n');
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = 'Copiado';
    setTimeout(() => {
      button.textContent = 'Copiar';
    }, 1500);
  } catch {
    showBanner('Não foi possível copiar: o navegador não permitiu usar a área de transferência.');
  }
}

const blockRenderers = {
  text(block) {
    const node = el('div', { class: 'block block-text' });
    node.innerHTML = DOMPurify.sanitize(marked.parse(block.text));
    return node;
  },

  chart(block) {
    const node = el('div', { class: 'block block-chart' });
    node.append(el('h4', {}, block.title));
    const wrap = el('div', { class: 'canvas-wrap' });
    wrap.style.minHeight = `${chartHeight(block, 0)}px`;
    const canvas = el('canvas', { role: 'img', 'aria-label': block.title });
    wrap.append(canvas);
    node.append(wrap);
    const chartNotice = truncationNotice(block, block.data.length);
    if (chartNotice) node.append(chartNotice);
    const chartOrigin = originFooter(block.origin);
    if (chartOrigin) node.append(chartOrigin);
    const chartColumns = [block.x, ...block.series];
    node.append(
      exportActions([
        ['Baixar PNG', () => chartPng(block)],
        ['Baixar CSV', () => saveCsv(chartColumns, block.data, block)],
      ])
    );

    // O Chart.js precisa do canvas no DOM para medir; desenha no próximo frame.
    requestAnimationFrame(() => {
      new Chart(canvas, chartConfig(block, { text: cssVar('--muted'), grid: cssVar('--border') }));
    });
    return node;
  },

  table(block) {
    const node = el('div', { class: 'block block-table' });
    if (block.title) node.append(el('h4', {}, block.title));
    const table = el('table');
    const head = el('tr');
    block.columns.forEach((col) => head.append(el('th', {}, col.label)));
    const thead = el('thead');
    thead.append(head);
    table.append(thead);
    const body = el('tbody');
    block.rows.forEach((row) => {
      const tr = el('tr');
      block.columns.forEach((col) => {
        const value = row[col.key];
        const cell = el(
          'td',
          col.type === 'number' ? { class: 'num' } : {},
          col.type === 'number' && typeof value === 'number' ? value.toLocaleString('pt-BR') : value ?? '—'
        );
        tr.append(cell);
      });
      body.append(tr);
    });
    table.append(body);
    node.append(table);
    const tableNotice = truncationNotice(block, block.rows.length);
    if (tableNotice) node.append(tableNotice);
    const tableOrigin = originFooter(block.origin);
    if (tableOrigin) node.append(tableOrigin);
    node.append(exportActions([['Baixar CSV', () => saveCsv(block.columns, block.rows, block)]]));
    return node;
  },

  dataset(block) {
    const node = el('div', { class: 'block block-dataset' });
    node.append(el('h4', {}, block.title));
    const total = (block.total_rows || 0).toLocaleString('pt-BR');
    const shown = (block.rows || []).length;
    node.append(
      el(
        'p',
        { class: 'block-notice' },
        `${total} ${block.total_rows === 1 ? 'linha' : 'linhas'} no total; prévia com ${shown}. O download é feito na página “Exportar dados” do SimCC, por administradores.`
      )
    );
    const table = el('table');
    const head = el('tr');
    block.columns.forEach((col) => head.append(el('th', {}, col.label)));
    const thead = el('thead');
    thead.append(head);
    table.append(thead);
    const body = el('tbody');
    (block.rows || []).forEach((row) => {
      const tr = el('tr');
      block.columns.forEach((col) => {
        const value = row[col.key];
        let text = value ?? '—';
        if (Array.isArray(value)) text = value.join('; ');
        else if (typeof value === 'number') text = value.toLocaleString('pt-BR');
        const numeric = col.type === 'integer' || col.type === 'number';
        tr.append(el('td', numeric ? { class: 'num' } : {}, text));
      });
      body.append(tr);
    });
    table.append(body);
    node.append(table);
    (block.notices || []).forEach((notice) => node.append(el('p', { class: 'block-notice' }, notice)));
    return node;
  },

  researchers(block) {
    const node = el('div', { class: 'block block-researchers' });
    node.append(el('h4', {}, block.title || 'Pesquisadores'));
    const ranking = rankingNotice(block);
    if (ranking) node.append(ranking);

    const list = el('div', { class: 'cards-list' });
    (block.researchers || []).forEach((r) => {
      const card = el('div', { class: 'card-item card-researcher' });

      const header = el('div', { class: 'card-header' });
      if (r.photo_url) {
        const img = el('img', {
          class: 'card-avatar',
          src: r.photo_url,
          alt: r.name,
          loading: 'lazy',
        });
        img.onerror = () => { img.style.display = 'none'; };
        header.append(img);
      }

      const titleGroup = el('div', { class: 'card-title-group' });
      titleGroup.append(el('div', { class: 'card-title' }, r.name));

      const sub = el('div', { class: 'card-subtitle' });
      if (r.lattes_id) {
        const lattesLink = el(
          'a',
          {
            class: 'card-link',
            href: `http://lattes.cnpq.br/${r.lattes_id}`,
            target: '_blank',
            rel: 'noopener noreferrer',
          },
          `Lattes: ${r.lattes_id}`
        );
        sub.append(lattesLink);
      }
      if (r.orcid) {
        const orcidLink = el(
          'a',
          {
            class: 'card-link',
            href: `https://orcid.org/${r.orcid}`,
            target: '_blank',
            rel: 'noopener noreferrer',
          },
          `ORCID: ${r.orcid}`
        );
        sub.append(orcidLink);
      }
      if (sub.children.length > 0) {
        titleGroup.append(sub);
      }

      const badges = el('div', { class: 'card-badges' });
      if (r.territory) {
        badges.append(el('span', { class: 'badge badge-accent' }, r.territory));
      }
      if (r.city || r.state) {
        const loc = [r.city, r.state].filter(Boolean).join(' - ');
        badges.append(el('span', { class: 'badge' }, loc));
      }
      (r.affiliations || []).forEach((aff) => {
        const instLabel = aff.institution_acronym || aff.institution_name;
        if (instLabel) {
          badges.append(el('span', { class: 'badge' }, instLabel));
        }
      });
      if (badges.children.length > 0) {
        titleGroup.append(badges);
      }

      header.append(titleGroup);
      card.append(header);

      if (r.abstract) {
        card.append(el('p', { class: 'card-abstract' }, r.abstract));
      }

      const m = r.metrics || {};
      const metricBar = el('div', { class: 'card-metrics' });
      const metricItems = [
        ['Artigos', m.articles],
        ['Livros', m.books],
        ['Capítulos', m.book_chapters],
        ['Patentes', m.patents],
        ['Softwares', m.software],
        ['H-index', m.h_index],
        ['Citações', m.citations],
      ];
      metricItems.forEach(([lbl, val]) => {
        if (val !== null && val !== undefined && val > 0) {
          const itemNode = el('div', { class: 'card-metric-item' });
          itemNode.innerHTML = `${lbl}: <strong>${Number(val).toLocaleString('pt-BR')}</strong>`;
          metricBar.append(itemNode);
        }
      });
      if (metricBar.children.length > 0) {
        card.append(metricBar);
      }

      const evidence = evidenceSection(r.evidence);
      if (evidence) card.append(evidence);

      list.append(card);
    });
    node.append(list);

    const notice = truncationNotice(block, (block.researchers || []).length);
    if (notice) node.append(notice);
    const origin = originFooter(block.origin);
    if (origin) node.append(origin);

    const csvCols = [
      { key: 'name', label: 'Nome' },
      { key: 'lattes_id', label: 'Lattes' },
      { key: 'territory', label: 'Território' },
      { key: 'institutions', label: 'Instituições' },
      { key: 'articles', label: 'Artigos' },
      { key: 'total_productions', label: 'Total de Produções' },
    ];
    const hasEvidence = (block.researchers || []).some((r) => r.evidence);
    if (hasEvidence) csvCols.push({ key: 'theme_productions', label: 'Produções sobre o tema' });
    const csvRows = (block.researchers || []).map((r) => ({
      name: r.name,
      lattes_id: r.lattes_id || '',
      territory: r.territory || '',
      institutions: (r.affiliations || [])
        .map((a) => a.institution_acronym || a.institution_name)
        .filter(Boolean)
        .join('; '),
      articles: r.metrics?.articles || 0,
      total_productions: r.metrics?.total_productions || 0,
      theme_productions: r.evidence ? r.evidence.total || 0 : '',
    }));
    node.append(
      exportActions([['Baixar CSV', () => saveCsv(csvCols, csvRows, block)]])
    );
    return node;
  },

  productions(block) {
    const PRODUCTION_TYPE_LABELS = {
      article: 'Artigo em Periódico',
      book: 'Livro',
      book_chapter: 'Capítulo de Livro',
      patent: 'Patente',
      software: 'Software',
      event: 'Participação em Evento',
      research_project: 'Projeto de Pesquisa',
      brand: 'Marca',
      guidance: 'Orientação',
      report: 'Relatório Técnico',
      magazine_text: 'Texto em Jornal/Revista',
      event_work: 'Trabalho em Evento',
    };
    const node = el('div', { class: 'block block-productions' });
    node.append(el('h4', {}, block.title || 'Produções Científicas e Tecnológicas'));

    const list = el('div', { class: 'cards-list' });
    (block.productions || []).forEach((p) => {
      const card = el('div', { class: 'card-item card-production' });

      const header = el('div', { class: 'card-header' });
      const titleGroup = el('div', { class: 'card-title-group' });

      const titleRow = el('div', { class: 'card-title' }, p.title);
      titleGroup.append(titleRow);

      const badges = el('div', { class: 'card-badges' });
      const typeLabel = p.type_label || PRODUCTION_TYPE_LABELS[p.type] || p.type;
      badges.append(el('span', { class: 'badge badge-accent' }, typeLabel));
      if (p.year) {
        badges.append(el('span', { class: 'badge' }, String(p.year)));
      }
      const d = p.details || {};
      if (d.qualis) {
        badges.append(el('span', { class: 'badge badge-qualis' }, `Qualis ${d.qualis}`));
      }
      if (badges.children.length > 0) {
        titleGroup.append(badges);
      }

      header.append(titleGroup);
      card.append(header);

      const authorsList = (p.authors || []).map((a) => a.name).filter(Boolean);
      if (authorsList.length > 0) {
        const authorsNode = el('div', { class: 'card-subtitle' });
        authorsNode.textContent = `Autores: ${authorsList.join(', ')}`;
        card.append(authorsNode);
      }

      const detailsGrid = el('div', { class: 'card-details-grid' });
      if (d.magazine) {
        const mag = el('span');
        mag.innerHTML = `Periódico: <strong>${d.magazine}</strong>`;
        detailsGrid.append(mag);
      }
      if (d.event_name) {
        const ev = el('span');
        ev.innerHTML = `Evento: <strong>${d.event_name}</strong>`;
        detailsGrid.append(ev);
      }
      if (d.status) {
        const st = el('span');
        st.innerHTML = `Status: <strong>${d.status}</strong>`;
        detailsGrid.append(st);
      }
      if (d.doi) {
        const doiSpan = el('span');
        const doiLink = el(
          'a',
          {
            class: 'card-link',
            href: d.doi.startsWith('http') ? d.doi : `https://doi.org/${d.doi}`,
            target: '_blank',
            rel: 'noopener noreferrer',
          },
          d.doi
        );
        doiSpan.append('DOI: ', doiLink);
        detailsGrid.append(doiSpan);
      }
      if (d.isbn) {
        const isbnSpan = el('span');
        isbnSpan.innerHTML = `ISBN: <strong>${d.isbn}</strong>`;
        detailsGrid.append(isbnSpan);
      }
      if (d.issn) {
        const issnSpan = el('span');
        issnSpan.innerHTML = `ISSN: <strong>${d.issn}</strong>`;
        detailsGrid.append(issnSpan);
      }
      if (detailsGrid.children.length > 0) {
        card.append(detailsGrid);
      }

      list.append(card);
    });
    node.append(list);

    const notice = truncationNotice(block, (block.productions || []).length);
    if (notice) node.append(notice);
    const origin = originFooter(block.origin);
    if (origin) node.append(origin);

    const csvCols = [
      { key: 'title', label: 'Título' },
      { key: 'type', label: 'Tipo' },
      { key: 'year', label: 'Ano' },
      { key: 'authors', label: 'Autores' },
      { key: 'qualis', label: 'Qualis' },
      { key: 'doi', label: 'DOI' },
      { key: 'magazine', label: 'Periódico/Evento' },
    ];
    const csvRows = (block.productions || []).map((p) => ({
      title: p.title,
      type: p.type_label || PRODUCTION_TYPE_LABELS[p.type] || p.type,
      year: p.year || '',
      authors: (p.authors || []).map((a) => a.name).join('; '),
      qualis: p.details?.qualis || '',
      doi: p.details?.doi || '',
      magazine: p.details?.magazine || p.details?.event_name || '',
    }));
    node.append(
      exportActions([['Baixar CSV', () => saveCsv(csvCols, csvRows, block)]])
    );
    return node;
  },

  research_groups(block) {
    const node = el('div', { class: 'block block-research-groups' });
    node.append(el('h4', {}, block.title || 'Grupos de Pesquisa'));

    const list = el('div', { class: 'cards-list' });
    (block.research_groups || []).forEach((g) => {
      const card = el('div', { class: 'card-item card-research-group' });
      const titleGroup = el('div', { class: 'card-title-group' });
      titleGroup.append(el('div', { class: 'card-title' }, g.name));

      if (g.dgp_id) {
        const sub = el('div', { class: 'card-subtitle' }, `DGP: ${g.dgp_id}`);
        if (sub.children.length > 0) {
        titleGroup.append(sub);
      }
      }

      const badges = el('div', { class: 'card-badges' });
      if (g.status) badges.append(el('span', { class: 'badge badge-accent' }, g.status));
      const inst = g.institution || {};
      const instLabel = g.institution_label || inst.institution_acronym || inst.institution_name;
      if (instLabel) {
        const label = inst.unit ? `${instLabel} · ${inst.unit}` : instLabel;
        badges.append(el('span', { class: 'badge' }, label));
      }
      if (g.formation_year) badges.append(el('span', { class: 'badge' }, `Desde ${g.formation_year}`));
      if (g.city || g.state) {
        badges.append(el('span', { class: 'badge' }, [g.city, g.state].filter(Boolean).join(' - ')));
      }
      if (g.area) badges.append(el('span', { class: 'badge' }, g.area));
      if (badges.children.length > 0) titleGroup.append(badges);

      card.append(el('div', { class: 'card-header' }, titleGroup));

      if (g.repercussion) {
        card.append(el('p', { class: 'card-abstract' }, g.repercussion));
      }

      const detailsGrid = el('div', { class: 'card-details-grid' });
      const leaders = g.leaders || [];
      if (leaders.length > 0) {
        const span = el('span');
        span.append('Líderes: ');
        leaders.forEach((l, idx) => {
          if (idx > 0) span.append(', ');
          if (l.lattes_id) {
            span.append(el('a', {
              class: 'card-link',
              href: `http://lattes.cnpq.br/${l.lattes_id}`,
              target: '_blank',
              rel: 'noopener noreferrer',
            }, l.name));
          } else {
            span.append(el('strong', {}, l.name));
          }
        });
        detailsGrid.append(span);
      }
      const lines = g.research_lines || [];
      if (lines.length > 0) {
        const shown = lines.slice(0, 4).join('; ');
        const suffix = lines.length > 4 ? ` (+${lines.length - 4})` : '';
        const span = el('span');
        span.append('Linhas: ', el('strong', {}, `${shown}${suffix}`));
        detailsGrid.append(span);
      }
      const sectors = g.sectors || [];
      if (sectors.length > 0) {
        const span = el('span');
        span.append('Setores: ', el('strong', {}, sectors.join('; ')));
        detailsGrid.append(span);
      }
      if (detailsGrid.children.length > 0) card.append(detailsGrid);

      const m = g.metrics || {};
      const metricBar = el('div', { class: 'card-metrics' });
      [
        ['Membros', m.members_count],
        ['Líderes', m.leaders_count],
        ['Linhas de pesquisa', m.lines_count],
      ].forEach(([lbl, val]) => {
        if (val !== null && val !== undefined && val > 0) {
          const itemNode = el('div', { class: 'card-metric-item' });
          itemNode.append(`${lbl}: `, el('strong', {}, Number(val).toLocaleString('pt-BR')));
          metricBar.append(itemNode);
        }
      });
      if (metricBar.children.length > 0) card.append(metricBar);

      list.append(card);
    });
    node.append(list);

    const notice = truncationNotice(block, (block.research_groups || []).length);
    if (notice) node.append(notice);
    const origin = originFooter(block.origin);
    if (origin) node.append(origin);

    const csvCols = [
      { key: 'name', label: 'Nome' },
      { key: 'dgp_id', label: 'DGP' },
      { key: 'status', label: 'Situação' },
      { key: 'formation_year', label: 'Ano de formação' },
      { key: 'area', label: 'Área predominante' },
      { key: 'institution', label: 'Instituição sede' },
      { key: 'location', label: 'Cidade/UF' },
      { key: 'leaders', label: 'Líderes' },
      { key: 'members_count', label: 'Membros' },
      { key: 'lines_count', label: 'Linhas de pesquisa' },
    ];
    const csvRows = (block.research_groups || []).map((g) => ({
      name: g.name,
      dgp_id: g.dgp_id || '',
      status: g.status || '',
      formation_year: g.formation_year || '',
      area: g.area || '',
      institution: g.institution_label || g.institution?.institution_acronym || g.institution?.institution_name || '',
      location: [g.city, g.state].filter(Boolean).join(' - '),
      leaders: (g.leaders || []).map((l) => l.name).join('; '),
      members_count: g.metrics?.members_count || 0,
      lines_count: g.metrics?.lines_count || 0,
    }));
    node.append(exportActions([['Baixar CSV', () => saveCsv(csvCols, csvRows, block)]]));
    return node;
  },

  graduate_programs(block) {
    const node = el('div', { class: 'block block-graduate-programs' });
    node.append(el('h4', {}, block.title || 'Programas de Pós-Graduação'));

    const list = el('div', { class: 'cards-list' });
    (block.graduate_programs || []).forEach((p) => {
      const card = el('div', { class: 'card-item card-graduate-program' });
      const titleGroup = el('div', { class: 'card-title-group' });
      const fullTitle = p.acronym ? `${p.name} (${p.acronym})` : p.name;
      titleGroup.append(el('div', { class: 'card-title' }, fullTitle));

      if (p.code) {
        titleGroup.append(el('div', { class: 'card-subtitle' }, `Código CAPES: ${p.code}`));
      }

      const badges = el('div', { class: 'card-badges' });
      if (p.level) badges.append(el('span', { class: 'badge badge-accent' }, p.level));
      if (p.rating) badges.append(el('span', { class: 'badge badge-qualis' }, `Nota CAPES ${p.rating}`));
      const inst = p.institution || {};
      const instLabel = p.institution_label || inst.institution_acronym || inst.institution_name;
      if (instLabel) badges.append(el('span', { class: 'badge' }, instLabel));
      if (p.modality) badges.append(el('span', { class: 'badge' }, p.modality));
      if (p.city || p.state) {
        badges.append(el('span', { class: 'badge' }, [p.city, p.state].filter(Boolean).join(' - ')));
      }
      if (badges.children.length > 0) titleGroup.append(badges);

      card.append(el('div', { class: 'card-header' }, titleGroup));

      const detailsGrid = el('div', { class: 'card-details-grid' });
      if (p.area) {
        const span = el('span');
        span.append('Área de avaliação: ', el('strong', {}, p.area));
        detailsGrid.append(span);
      }
      if (p.basic_area) {
        const span = el('span');
        span.append('Área básica: ', el('strong', {}, p.basic_area));
        detailsGrid.append(span);
      }
      if (detailsGrid.children.length > 0) card.append(detailsGrid);

      const researchersCount = p.metrics?.researchers_count;
      if (researchersCount !== null && researchersCount !== undefined) {
        const metricBar = el('div', { class: 'card-metrics' });
        const itemNode = el('div', { class: 'card-metric-item' });
        itemNode.append('Docentes vinculados: ', el('strong', {}, Number(researchersCount).toLocaleString('pt-BR')));
        metricBar.append(itemNode);
        card.append(metricBar);
      }

      list.append(card);
    });
    node.append(list);

    const notice = truncationNotice(block, (block.graduate_programs || []).length);
    if (notice) node.append(notice);
    const origin = originFooter(block.origin);
    if (origin) node.append(origin);

    const csvCols = [
      { key: 'name', label: 'Nome' },
      { key: 'acronym', label: 'Sigla' },
      { key: 'code', label: 'Código CAPES' },
      { key: 'level', label: 'Nível' },
      { key: 'rating', label: 'Nota CAPES' },
      { key: 'modality', label: 'Modalidade' },
      { key: 'area', label: 'Área de avaliação' },
      { key: 'basic_area', label: 'Área básica' },
      { key: 'institution', label: 'Instituição' },
      { key: 'location', label: 'Cidade/UF' },
      { key: 'researchers_count', label: 'Docentes vinculados' },
    ];
    const csvRows = (block.graduate_programs || []).map((p) => ({
      name: p.name,
      acronym: p.acronym || '',
      code: p.code || '',
      level: p.level || '',
      rating: p.rating || '',
      modality: p.modality || '',
      area: p.area || '',
      basic_area: p.basic_area || '',
      institution: p.institution_label || p.institution?.institution_acronym || p.institution?.institution_name || '',
      location: [p.city, p.state].filter(Boolean).join(' - '),
      researchers_count: p.metrics?.researchers_count || 0,
    }));
    node.append(exportActions([['Baixar CSV', () => saveCsv(csvCols, csvRows, block)]]));
    return node;
  },
};

function suggestionsBlock(block) {
  const node = el('div', { class: 'block block-suggestions' });
  block.questions.forEach((question) => {
    const button = el('button', { class: 'suggestion', type: 'button' }, question);
    button.addEventListener('click', () => {
      $('content').value = question;
      $('composer').requestSubmit();
    });
    node.append(button);
  });
  return node;
}

function renderBlocks(blocks) {
  const fragment = document.createDocumentFragment();
  blocks.forEach((block) => {
    if (block.type === 'suggestions') {
      fragment.append(suggestionsBlock(block));
      return;
    }
    const render = blockRenderers[block.type];
    // Tipos desconhecidos são ignorados; aqui mostramos um aviso só para a demo.
    fragment.append(
      render ? render(block) : el('div', { class: 'block block-unknown' }, `Bloco "${block.type}" ignorado (tipo desconhecido)`)
    );
  });
  return fragment;
}

function renderMessage(message, { pending = false } = {}) {
  const node = el('div', { class: `message ${message.role}${pending ? ' pending' : ''}` });
  node.append(renderBlocks(message.content));
  const time = message.created_at
    ? new Date(message.created_at).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })
    : 'enviando…';
  const meta = el('div', { class: 'meta' }, time);
  if (message.role === 'assistant' && message.created_at) {
    const copy = el('button', { class: 'block-action', type: 'button' }, 'Copiar');
    copy.addEventListener('click', () => copyMessage(message, copy));
    meta.append(' ', copy);
  }
  node.append(meta);
  return node;
}

// --- Status --------------------------------------------------------------------

async function loadStatus() {
  const apiPill = $('status-api');
  try {
    const health = await api('health');
    apiPill.textContent = `API ok · banco ${health.database}`;
    apiPill.className = 'pill ok';
  } catch {
    apiPill.textContent = 'API indisponível';
    apiPill.className = 'pill warn';
  }
}

// --- Conversas -------------------------------------------------------------------

function showBanner(message, retry) {
  const banner = $('banner');
  banner.textContent = message;
  banner.hidden = !message;
  if (!retry) return;
  const button = el('button', { class: 'banner-action', type: 'button' }, 'Tentar novamente');
  button.addEventListener('click', retry);
  banner.append(' ', button);
}

function setSending(sending) {
  state.sending = sending;
  $('send').textContent = sending ? 'Parar' : 'Enviar';
}

async function loadConversations() {
  const { conversations, total } = await api('conversations?limit=100');
  state.conversations = conversations;
  $('conversation-total').textContent = `${total} conversa${total === 1 ? '' : 's'}`;

  const list = $('conversation-list');
  list.replaceChildren();
  conversations.forEach((conversation) => {
    const item = el('li', conversation.id === state.current?.id ? { class: 'active' } : {});
    item.append(
      el('span', { class: conversation.title ? 'title' : 'title untitled' }, conversation.title || 'Nova conversa'),
      el('time', {}, new Date(conversation.updated_at).toLocaleString('pt-BR'))
    );
    item.addEventListener('click', () => openConversation(conversation.id));
    list.append(item);
  });
}

function showCurrentHeader() {
  $('chat-title').textContent = state.current
    ? state.current.title || 'Nova conversa'
    : 'Nova conversa';
  $('chat-actions').hidden = !state.current;
  showQuestionCounter();
}

function showQuestionCounter() {
  const counter = $('question-counter');
  const limit = state.current?.questions_limit;
  counter.hidden = !limit;
  if (!limit) return;
  const remaining = Math.max(limit - state.current.questions_asked, 0);
  counter.classList.toggle('warn', remaining <= 1);
  if (remaining === 0) {
    counter.textContent = 'Limite de perguntas atingido. Use o botão "+ Nova conversa".';
  } else if (remaining === 1) {
    counter.textContent = 'Última pergunta desta conversa.';
  } else {
    counter.textContent = `Restam ${remaining} de ${limit} perguntas`;
  }
}

// --- Sugestões de perguntas --------------------------------------------------

const SUGGESTED_QUESTIONS = [
  'Quantas bolsas foram concedidas em cada modalidade em 2023?',
  'Quais as 5 instituições com mais bolsas?',
  'Como as bolsas se distribuem por grande área do conhecimento?',
  'Quantas bolsas estão ativas hoje?',
  'Como evoluiu o número de bolsas por ano desde 2018?',
  'Quantos projetos com bolsa tratam de agricultura familiar?',
  'Quantos bolsistas têm currículo Lattes identificado?',
  'Quantos artigos foram publicados por ano desde 2020?',
  'Quantos artigos Qualis A1 foram publicados desde 2022?',
  'Quais pesquisadores têm mais artigos?',
  'Que artigos tratam de inteligência artificial?',
  'Quantas patentes foram concedidas desde 2020?',
  'Quais instituições têm mais pesquisadores no Simcc?',
  'Que projetos de pesquisa do currículo Lattes tratam de educação?',
  'Quantos projetos sobre dengue existem?',
];
const SUGGESTIONS_SHOWN = 4;

// Sorteadas uma vez a cada acesso à página (Fisher-Yates).
const suggestions = [...SUGGESTED_QUESTIONS];
for (let i = suggestions.length - 1; i > 0; i -= 1) {
  const j = Math.floor(Math.random() * (i + 1));
  [suggestions[i], suggestions[j]] = [suggestions[j], suggestions[i]];
}
suggestions.length = SUGGESTIONS_SHOWN;

// Tela de conversa vazia: sai junto com `.empty` quando a conversa começa.
function emptyState(text) {
  const empty = el('div', { class: 'empty' });
  empty.append(el('p', {}, text));
  const list = el('div', { class: 'suggestions' });
  list.append(
    ...suggestions.map((question) => {
      const button = el('button', { class: 'suggestion', type: 'button' }, question);
      button.addEventListener('click', () => {
        $('content').value = question;
        $('composer').requestSubmit();
      });
      return button;
    })
  );
  empty.append(list);
  return empty;
}

async function openConversation(id) {
  showBanner('');
  state.current = await api(`conversations/${id}`);
  const { messages } = await api(`conversations/${id}/messages`);

  showCurrentHeader();

  const container = $('messages');
  container.replaceChildren();
  if (!messages.length) {
    container.append(emptyState('Nenhuma mensagem ainda. A primeira mensagem define o título.'));
  }
  messages.forEach((message) => container.append(renderMessage(message)));
  container.scrollTop = container.scrollHeight;
  await loadConversations();
  $('content').focus();
}

async function createConversation() {
  const conversation = await api('conversations', { method: 'POST', body: '{}' });
  await openConversation(conversation.id);
}

async function renameConversation() {
  const title = prompt('Novo título da conversa:', state.current.title || '');
  if (!title?.trim()) return;
  try {
    await api(`conversations/${state.current.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ title: title.trim() }),
    });
    await openConversation(state.current.id);
  } catch (error) {
    showBanner(`Não foi possível renomear: ${error.message}`);
  }
}

async function deleteConversation() {
  if (!confirm('Excluir esta conversa e todas as mensagens?')) return;
  await api(`conversations/${state.current.id}`, { method: 'DELETE' });
  state.current = null;
  showCurrentHeader();
  $('messages').replaceChildren(emptyState('Conversa excluída. Escreva uma nova pergunta para começar outra.'));
  await loadConversations();
}

async function sendMessage(event) {
  event.preventDefault();
  const content = $('content').value.trim();
  if (!content || state.sending) return;

  setSending(true);
  state.abort = new AbortController();
  showBanner('');

  const container = $('messages');
  container.querySelector('.empty')?.remove();
  // Mensagem otimista: substituída pela versão persistida quando a API responde.
  const optimistic = renderMessage({ role: 'user', content: [{ type: 'text', text: content }] }, { pending: true });
  const typing = el('div', { class: 'message assistant typing', role: 'status' }, 'Maria está respondendo');
  container.append(optimistic, typing);
  container.scrollTop = container.scrollHeight;

  let userNode = optimistic;
  let partial = null; // balão com a resposta em geração
  let textPart = null; // texto em geração e o nó que o mostra
  try {
    // Sem conversa selecionada, a primeira mensagem cria uma nova.
    if (!state.current) {
      state.current = await api('conversations', { method: 'POST', body: '{}' });
      showCurrentHeader();
    }
    for await (const { event, data } of streamEvents(
      `conversations/${state.current.id}/messages/stream`,
      { content },
      state.abort.signal
    )) {
      if (event === 'message.user') {
        const node = renderMessage(data, { pending: true });
        userNode.replaceWith(node);
        userNode = node;
      } else if (event === 'activity') {
        typing.textContent = data.description || 'Maria está consultando os dados…';
        container.scrollTop = container.scrollHeight;
      } else if (event === 'content.delta') {
        if (!partial) {
          partial = el('div', { class: 'message assistant' });
          typing.replaceWith(partial);
        }
        // Anexa cada parte uma vez, para não recriar os gráficos já exibidos.
        if (data.type === 'text' && data.text) {
          const textBlock = { type: 'text', text: (textPart?.block.text ?? '') + data.text };
          const node = blockRenderers.text(textBlock);
          if (textPart) textPart.node.replaceWith(node);
          else partial.append(node);
          textPart = { block: textBlock, node };
        } else if (data.block) {
          textPart = null;
          partial.append(renderBlocks([data.block]));
        }
        container.scrollTop = container.scrollHeight;
      } else if (event === 'message.assistant') {
        // Versão persistida substitui o texto parcial; a pergunta também foi gravada.
        state.abort = null;
        userNode.classList.remove('pending');
        (partial ?? typing).replaceWith(renderMessage(data));
        partial = null;
      } else if (event === 'error') {
        const error = new Error(data.detail);
        error.status = 'stream';
        throw error;
      }
    }
    $('content').value = '';
    state.current = await api(`conversations/${state.current.id}`);
    showCurrentHeader();
    await loadConversations();
  } catch (error) {
    // Nada foi gravado: remove a pergunta e o texto parcial.
    userNode.remove();
    partial?.remove();
    if (error.name === 'AbortError') {
      showBanner('Resposta interrompida. Nada foi gravado na conversa.');
      return;
    }
    const hint =
      error.status === 429
        ? ' Use o botão "+ Nova conversa".'
        : error.status === 503
          ? ' Configure OPENAI_API_KEY no .env e reinicie a API.'
          : error.status === 'stream'
            ? ' Nada foi gravado na conversa; tente novamente.'
            : '';
    const status = typeof error.status === 'number' ? ` ${error.status}` : '';
    // A mensagem da API pode já terminar em ponto (limites da conversa).
    const message = error.message.replace(/[.\s]+$/, '');
    const retry = error.status === 429 || error.status === 503
      ? null
      : () => {
          $('content').value = content;
          $('composer').requestSubmit();
        };
    showBanner(`Erro${status}: ${message}.${hint}`, retry);
  } finally {
    typing.remove();
    state.abort = null;
    setSending(false);
    container.scrollTop = container.scrollHeight;
    $('content').focus();
  }
}

// --- Exemplo do contrato de blocos -----------------------------------------------

const SAMPLE_CONTENT = [
  {
    type: 'text',
    text: 'Entre **2021 e 2024** o número de bolsas cresceu de forma contínua. Os valores abaixo são *ilustrativos*:',
  },
  {
    type: 'chart',
    chart_type: 'bar',
    title: 'Bolsas de pesquisa concedidas por ano (exemplo)',
    x: { key: 'ano', label: 'Ano', type: 'category' },
    series: [
      { key: 'mestrado', label: 'Mestrado', unit: 'bolsas' },
      { key: 'doutorado', label: 'Doutorado', unit: 'bolsas' },
    ],
    data: [
      { ano: '2021', mestrado: 410, doutorado: 220 },
      { ano: '2022', mestrado: 455, doutorado: 248 },
      { ano: '2023', mestrado: 498, doutorado: 270 },
      { ano: '2024', mestrado: 530, doutorado: 301 },
    ],
    origin: {
      sources: ['Fomento à Pesquisa'],
      description: 'Bolsas por ano e modalidade',
      queried_at: '2026-10-23T08:00:00Z',
      coverage: null,
    },
  },
  { type: 'text', text: 'O **doutorado** cresceu menos em números absolutos. A distribuição por território vem a seguir:' },
  {
    type: 'table',
    title: 'Distribuição por território (exemplo)',
    columns: [
      { key: 'territorio', label: 'Território', type: 'string' },
      { key: 'bolsas', label: 'Bolsas', type: 'number' },
      { key: 'participacao', label: 'Participação (%)', type: 'number' },
    ],
    rows: [
      { territorio: 'Metropolitano de Salvador', bolsas: 512, participacao: 61.9 },
      { territorio: 'Portal do Sertão', bolsas: 118, participacao: 14.3 },
      { territorio: 'Litoral Sul', bolsas: 97, participacao: 11.7 },
      { territorio: 'Outros', bolsas: 104, participacao: 12.1 },
    ],
  },
  {
    type: 'chart',
    chart_type: 'bar',
    orientation: 'horizontal',
    stacking: 'absolute',
    title: 'Produção por território e tipo (exemplo)',
    x: { key: 'territorio', label: 'Território', type: 'category' },
    series: [
      { key: 'artigos', label: 'Artigos', unit: null },
      { key: 'livros', label: 'Livros', unit: null },
    ],
    group: { key: 'tipo', label: 'Tipo' },
    data: [
      { territorio: 'Metropolitano de Salvador', artigos: 840, livros: 96 },
      { territorio: 'Portal do Sertão', artigos: 212, livros: 31 },
      { territorio: 'Litoral Sul', artigos: 187, livros: 22 },
      { territorio: 'Sudoeste Baiano', artigos: 143, livros: 18 },
    ],
  },
  {
    type: 'researchers',
    title: 'Especialistas em dengue (exemplo)',
    researchers: [
      {
        id: '1',
        name: 'Dra. Maria Santos Silva',
        affiliations: [
          { institution_name: 'Universidade Federal da Bahia', institution_acronym: 'UFBA', city_name: 'Salvador' }
        ],
        evidence: {
          total: 38,
          by_type: { ARTICLE: 30, PARTICIPATION_EVENT: 6, PATENT: 2 },
          items: [
            { type: 'ARTICLE', title: 'Epidemiologia e vigilância genômica do vírus Dengue no estado da Bahia', year: 2024 },
            { type: 'PATENT', title: 'Kit de diagnóstico rápido para arboviroses', year: 2023 },
            { type: 'PROFILE', title: null, year: null },
          ],
        },
      }
    ],
    total: 438,
    truncated: false,
    origin: {
      sources: ['Produção científica (Simcc)'],
      description: 'Buscando especialistas em dengue',
      queried_at: '2026-11-06T10:00:00Z',
    },
    ranking: {
      term: 'dengue',
      criterion: 'Ordem por relevância do termo no resumo do currículo e nas produções, com o mesmo critério da busca do Simcc.',
      fields: [
        'Títulos de artigos, livros, capítulos, patentes, softwares e eventos',
        'Palavras-chave e resumos dos artigos (OpenAlex)',
        'Áreas de atuação',
        'Nome e resumo do currículo',
      ],
      data_as_of: '2026-11-08T03:00:00Z',
    },
  },
  {
    type: 'productions',
    title: 'Produções científicas recentes (exemplo)',
    productions: [
      {
        id: '101',
        type: 'article',
        title: 'Epidemiologia e vigilância genômica do vírus Dengue no estado da Bahia',
        type_label: 'Artigo em Periódico',
        year: 2024,
      },
      {
        id: '202',
        type: 'research_project',
        title: 'Vigilância integrada de arboviroses urbanas na Bahia',
        type_label: 'Projeto de Pesquisa',
        year: 2025,
      }
    ],
    total: 2,
    origin: {
      sources: ['Produção científica (Simcc)'],
      description: 'Produções científicas recentes',
      queried_at: '2026-11-06T10:00:00Z',
    }
  },
  {
    type: 'research_groups',
    title: 'Grupos de pesquisa em saúde na Bahia (exemplo)',
    research_groups: [
      {
        id: 'gp-1',
        name: 'Núcleo de Estudos em Saúde Coletiva e Arboviroses',
        institution_label: 'UFBA',
      }
    ],
    total: 1,
    origin: {
      sources: ['Grupos de pesquisa (ODA · SIMCC)'],
      description: 'Grupos certificados na área de Saúde Coletiva',
      queried_at: '2026-11-06T10:00:00Z',
    }
  },
  {
    type: 'graduate_programs',
    title: 'Programas de pós-graduação em destaque (exemplo)',
    graduate_programs: [
      {
        id: 'ppg-1',
        name: 'Programa de Pós-Graduação em Saúde Coletiva',
        acronym: 'PPGSC',
        institution_label: 'UFBA',
      }
    ],
    total: 1,
    origin: {
      sources: ['Produção científica (Simcc)'],
      description: 'Programas de pós-graduação da UFBA',
      queried_at: '2026-11-06T10:00:00Z',
    }
  },
  {
    type: 'dataset',
    title: 'Programas de pós-graduação com artigos A1 e A2 (exemplo)',
    source: 'simcc',
    spec: {
      grain: 'graduate_program',
      columns: ['name', 'institution', 'articles_a1', 'articles_a2'],
      filters: { collection: ['simcc'] },
      window: { year_start: 2021, year_end: 2024 },
      sort: { key: 'articles_a1', order: 'desc' },
    },
    columns: [
      { key: 'name', label: 'Nome', type: 'string' },
      { key: 'institution', label: 'Instituição (sede)', type: 'string' },
      { key: 'articles_a1', label: 'Artigos A1', type: 'integer' },
      { key: 'articles_a2', label: 'Artigos A2', type: 'integer' },
    ],
    rows: [
      { name: 'Saúde Coletiva', institution: 'UFBA', articles_a1: 84, articles_a2: 120 },
      { name: 'Ciência de Alimentos', institution: 'UFBA', articles_a1: 51, articles_a2: 73 },
    ],
    total_rows: 62,
    notices: ['Cada produção conta uma vez por linha. Somar linhas repete produções em coautoria entre programas.'],
  },
  { type: 'map', region: 'BA', note: 'Tipo futuro: clientes atuais ignoram com segurança.' },
];

function renderSample() {
  $('sample-rendered').replaceChildren(renderBlocks(SAMPLE_CONTENT));
  $('sample-json').textContent = JSON.stringify({ role: 'assistant', content: SAMPLE_CONTENT }, null, 2);
}

// --- Abas e inicialização ----------------------------------------------------------

let sampleRendered = false;
document.querySelectorAll('.tab').forEach((tab) => {
  tab.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === tab));
    document.querySelectorAll('.panel').forEach((p) => p.classList.toggle('active', p.id === `tab-${tab.dataset.tab}`));
    // Renderiza o exemplo só quando visível, para o Chart.js medir o canvas.
    if (tab.dataset.tab === 'blocks' && !sampleRendered) {
      renderSample();
      sampleRendered = true;
    }
  });
});

$('new-conversation').addEventListener('click', createConversation);
$('rename-conversation').addEventListener('click', renameConversation);
$('delete-conversation').addEventListener('click', deleteConversation);
$('composer').addEventListener('submit', sendMessage);
// Só o clique interrompe: Enter durante a geração continua sem efeito.
$('send').addEventListener('click', (event) => {
  if (!state.sending) return;
  event.preventDefault();
  state.abort?.abort();
});
$('content').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    $('composer').requestSubmit();
  }
});

$('messages').replaceChildren(
  emptyState('Escreva sua pergunta abaixo ou escolha uma sugestão. A conversa é criada e salva automaticamente.')
);
loadStatus();
loadConversations();
