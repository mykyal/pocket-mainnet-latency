"""Typeset the fixed study from the same estimates used by the explorer."""
from contextlib import chdir
import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import matplotlib as mpl
mpl.use('pdf')
from matplotlib import pyplot as plt
from matplotlib.collections import PolyCollection
import numpy as np

from analysis.inputs import GEO, LABELS, NAMES, ORIGINAL, PINS, WARM
from charts import chart_data

INK = '#162d42'
COLORS = ['#2466ac', '#00846e', '#bd6705', '#7947aa']
LOSSES = ('inverse_mean', 'inverse_median', 'absolute_ms')


def models(x):
    return x['models']['inverse_mean']


def tables(d, trials):
    original, warm = [d[c]['suppliers'] for c in ('original', 'warm')]
    comp, example = d['comparison'], d['example']

    def tab(key, titles, rows, left=1):
        columns = titles.split('|')
        fmt = 'l' * left + 'r' * (len(columns) - left)
        with open(key + '.tex', 'w', encoding='utf-8') as f:
            print(r'\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}' + fmt + r'@{}}\toprule', file=f)
            if key in ('forecast', 'origins', 'errors'):
                first = 3 if key == 'errors' else 2
                a, b, last = ('Original', 'Warm', 4) if key == 'origins' else ('MAPE (\\%)', 'MAE (ms)', 3)
                print(' & ' * (first-1) + r'\multicolumn{3}{c}{' + a + r'} & \multicolumn{'
                      + str(last) + '}{c}{' + b + r'} \\', file=f)
                print(r'\cmidrule(lr){%d-%d}\cmidrule(l){%d-%d}' %
                      (first, first+2, first+3, len(columns)), file=f)
            print(' & '.join(columns), r'\\ \midrule', file=f)
            for row in rows:
                assert len(row) == len(columns)
                print(' & '.join(f'{v:.2f}' if isinstance(v, float) else str(v) for v in row), r'\\', file=f)
            print(r'\bottomrule\end{tabular*}', file=f)

    tab('sequence', 'Position|Request|Purpose', [
        ['1', 'Chain identifier', 'Check the chain and open a connection'],
        ['2--3', 'Block and known balance', 'Confirm the block and a positive balance'],
        ['4--6', 'Three new balances', 'Time three different addresses'],
        ['7', 'Repeat the second balance', 'Check the previous answer'],
        ['8--10', 'Three new balances', 'Finish primary sampling'],
        ['11--12', 'Known balance and block', 'Detect a change by the end']], 3)
    tab('coverage', 'Campaign|Suppliers|Valid primaries|TCP times|Usable cells|Planned cells',
        [[name, len(xs), f"{sum(x['total'] for x in xs):,}", f"{d[key]['tcp_count']:,}",
          d[key]['eligible'], len(xs)*31*6]
         for key, name, xs in [('original', 'Original', original), ('warm', 'Warm', warm)]])
    tab('minima', 'Supplier|Fastest probe|Median (ms)|Sessions|Wins',
        [[name, LABELS[np.argmin(x['median'])], min(x['median']),
          f"{sum(np.nanargmin(np.array(v, float)) == np.argmin(x['median']) for v in x['sessions'])}/6",
          sum(i == np.argmin(a) for a in zip(*(z['median'] for z in warm)))]
         for i, (name, x) in enumerate(zip(NAMES, warm))], 2)
    tab('paired', r'Supplier|Original (ms)|Warm (ms)|Reduction (\%)|Rank $\rho$',
        [[name, min(x['median']), min(y['median']), float(np.median(c)), f'{r:.3f}']
         for name, x, y, c, r in zip(NAMES, original, warm, comp['changes'], comp['rank'])])
    tab('weights', 'Campaign|Training weight|Reference|Easy2Stake|Kalorius|NodeFleet|QSpider',
        [[camp, wt, LABELS[xs[0]['models'][obj][0]['sites'][0]],
          *[x['models'][obj][0]['mape'] for x in xs], *(['---'] if len(xs) == 3 else [])]
         for camp, xs in [('Original', original), ('Warm', warm)]
         for wt, obj in zip([r'$1/\bar y_i$', r'$1/y_i$', '$1$'], LOSSES)], 3)
    tab('worked', r'$K$|References|$x$ (ms)|$\alpha$|$\beta$ (ms)|Prediction (ms)|APE (\%)',
        [[i, ' + '.join(LABELS[j] for j in v['sites']), f"{v['tcp']:.3f}", v['scale'],
          f"{v['intercept']:.3f}", f"{v['prediction']:.3f}",
          100 * abs(v['prediction'] / np.median(warm[3]['raw'][0][25]) - 1)]
         for i, v in enumerate(example['mexico'], 1)], 2)
    tab('errors', r'Holdout|Supplier|1|2|3|1|2|3',
        [[title, name, *[minrow(pair, key, v) for key in ('mape', 'mae') for v in pair]]
         for title, which in [('Session', False), ('Group + session', True)]
         for name, x in zip(NAMES, warm)
         for pair in [[m['blocked'] if which else m for m in models(x)]]], 2)
    tab('transfer', r'Supplier|Session|One origin|Group|Group, $1/y_i$|Group, fastest',
        [[name, models(x)[0]['mape'], x['checks']['held_origin'][0][1], models(x)[0]['blocked']['mape'],
          x['models']['inverse_median'][0]['blocked']['mape'], x['checks']['fast_block']['mape']]
         for name, x in zip(NAMES, warm)])
    tab('forecast', 'Supplier|History|One|Two|History|One|Two',
        [[name, *[m[key] for key in ['mape', 'mae'] for m in [c['past'], *c['forward']]]]
         for name, c in zip(NAMES, [x['checks'] for x in warm])])
    tab('spain', 'Supplier|Rest, one|Rest, two|Spain, one|Spain, two',
        [[name, *[v[1] for v in x['checks']['omitted'][20]], *x['checks']['spain']]
         for name, x in zip(NAMES, warm)])
    tab('hk', r'Supplier|Original|Warm|Known|Repeat|Chain$^*$|Block',
        [[name, original[i]['median'][1] if i < 3 else '---', x['median'][1],
          *[x['hk'][k] for k in ['known', 'repeat', 'chain', 'block']]]
         for i, (name, x) in enumerate(zip(NAMES, warm))])
    q = warm[3]
    scenarios = [('Session holdout', models(q)), ('Group and session', [m['blocked'] for m in models(q)])]
    scenarios += [(label, q['checks'][key]) for key, label in [
        ('controls', 'All controls required'), ('noMexico', 'Mexico column excluded'),
        ('free', r'Slope in $[0,4]$'), ('dropThree', 'Three leading origins omitted')]]
    tab('sensitivity', r'Comparison|One (\%)|Two (\%)|Gain (pp)|Two wins',
        [[label, a['mape'], b['mape'], f"{a['mape'] - b['mape']:.3f}",
          f"{sum(va[1] > vb[1] for va, vb in zip(a['folds'], b['folds']))}/6"]
         for label, (a, b, *_) in scenarios])
    tab('tails', r'Supplier|Valid|Over 1 s|Origins|P99 (ms)|Max (ms)|Share (\%)',
        [[name, f"{x['total']:,}", x['slow'], x['slow_regions'], x['p99'], x['peak'], x['time_share']]
         for name, x in zip(NAMES, warm)])
    tab('controls', 'Target|Reference|Correct in all six|One|Two|Two wins',
        [[a, b, f"{sum(x['correct'] == 6 for x in rows)}/31",
          *np.mean([np.array(x['scores'])[:, 1] for x in rows], 0),
          sum(x['scores'][0][1] - x['scores'][1][1] > 1e-6 for x in rows)]
         for a, b, rows in [('Warm', 'Original', d['calibration']),
                            ('Original', 'Warm', d['reverse_calibration'])]], 2)
    tab('recovery', 'Candidate pool|Residual|One|Two|Three|Total',
        [[['Separated', 'European'][i % 2], ['None', 'Half'][i // 2], *counts, sum(counts)]
         for i in range(4) for counts in [[sum(t['exact'] == '1' for t in trials
             if t['scenario'] == str(i) and len(t['references'].split()) == k) for k in (1, 2, 3)]]], 2)
    tab('mixture', r'Hong Kong share (\%)|One selected|Two selected|Three selected',
        [[f'{100*share:g}', *[sum(t['selected_k'] == str(k) for t in trials
          if t['scenario'] == 'mixture' and float(t['hk_when_nearer']) == share) for k in (1, 2, 3)]]
         for share in (0, .125, .25, .5, .75, 1.)])
    tab('origins', 'Origin|E2S|KAL|NF|E2S|KAL|NF|QS',
        [[LABELS[i], *[x['median'][i] for x in original],
          *[minrow(warm, 'median', x, i) for x in warm]] for i in chart_data(d, GEO)['order']])


def minrow(rows, key, row, index=None):
    values = [v[key] if index is None else v[key][index] for v in rows]
    value = row[key] if index is None else row[key][index]
    return r'\textbf{%.2f}' % value if value == min(values) else f'{value:.2f}'


def figures(d):
    w = d['warm']['suppliers']
    spec = chart_data(d, GEO)
    mpl.rcParams.update({'font.family': ['Liberation Sans', 'DejaVu Sans'], 'font.size': 10, 'pdf.fonttype': 42,
        'axes.spines.top': False, 'axes.spines.right': False, 'axes.spines.left': False,
        'axes.spines.bottom': False, 'axes.axisbelow': True, 'axes.grid': True,
        'grid.color': '#dbe2e7', 'grid.linewidth': .55, 'xtick.major.size': 0, 'ytick.major.size': 0,
        'axes.labelcolor': INK, 'text.color': INK, 'xtick.color': INK, 'ytick.color': INK})

    def save(key):
        plt.savefig(key + '.pdf', bbox_inches='tight', pad_inches=.025, metadata={'CreationDate': None})
        plt.close()

    # Equal Earth, using approximate region centres.
    def project(points):
        lon, lat = np.radians(np.asarray(points).T)
        t = np.arcsin(np.sqrt(3) * np.sin(lat) / 2)
        a, b, c, e = 1.340264, -.081106, .000893, .003796
        y = t * (a + b*t**2 + c*t**6 + e*t**8)
        x = 2*np.sqrt(3)*lon*np.cos(t) / (3*(a + 3*b*t**2 + 7*c*t**6 + 9*e*t**8))
        return np.column_stack((x, y))

    _, ax = plt.subplots(figsize=(8, 3.3))
    ax.add_collection(PolyCollection([project(p) for p in GEO['world']], facecolor='#dce5eb',
                                     edgecolor='white', linewidth=.35))
    xy = project([(r['lon'], r['lat']) for r in GEO['regions']])
    win = np.argmin([x['median'] for x in w], axis=0)
    for i, name in enumerate(NAMES):
        if i in win:
            ax.scatter(*xy[win == i].T, s=29, zorder=2, color=COLORS[i], lw=.65, ec='white',
                       label=f'{name}   {sum(win == i)}')
    ax.axis('off')
    ax.set(xlim=(-2.67, 2.67), ylim=(-1.04, 1.29), aspect='equal')
    ax.legend(ncol=3, loc='upper center', bbox_to_anchor=(.5, .02), frameon=False, handletextpad=.1)
    save('map')

    _, ax = plt.subplots(figsize=(8.5, .87))
    ax.set(xlim=(0,4), ylim=(0,1))
    ax.axis('off')
    steps = [('Qualify', 'Agree on block\nand known balance'), ('Measure', 'Interleave controls\nand 6 new balances'),
             ('Time paths', '5 connections to\neach of 31 hosts'), ('Validate', 'Fit 5 sessions,\ntest the sixth')]
    for j, (head, body) in enumerate(steps):
        ax.text(j+.5,.84,head,ha='center',va='center',weight='bold',color=COLORS[0],fontsize=11)
        ax.text(j+.5,.36,body,ha='center',va='center',linespacing=1.32)
        if j:
            ax.annotate('', (j+.106,.56),(j-.106,.56),
                        arrowprops={'arrowstyle':'->','color':'#587485','lw':1.15})
    save('process')

    _, axes = plt.subplots(1, 3, figsize=(8.5, 2.15), sharey=True)
    for i, ax in enumerate(axes):
        base = np.array(d['original']['suppliers'][i]['median'])
        order = base.argsort()
        warm = np.array(w[i]['median'])[order]
        x = np.arange(1,32)
        ax.vlines(x, warm, base[order], color=COLORS[i], alpha=.35, linewidth=1)
        ax.scatter(x, base[order], marker='o', s=11, facecolors='white', edgecolors=COLORS[i], lw=.9)
        ax.scatter(x, warm, s=11, color=COLORS[i])
        ax.set(ylim=(-20,1020), yticks=[0,250,500,750,1000], xticks=[1,10,20,31],
               title=NAMES[i], xlabel='Original rank')
    axes[0].set_ylabel('Median (ms)')
    save('campaigns')

    _, axes = plt.subplots(1, 2, figsize=(8.3, 2.72))
    for i, ax in enumerate(axes):
        for j, x in enumerate(w):
            vals = [(v['blocked'] if i else v)['mape'] for v in models(x)]
            offset = (j-1.5)*.045
            ax.plot(np.arange(1,4)+offset, vals, color=COLORS[j], lw=1.25,
                    marker=['o','s','D','^'][j], ms=5.6, mec='white', mew=.45, label=NAMES[j])
        ax.set(xticks=[1,2,3], xlim=(.8,3.2), xlabel='Reference count',
               ylabel='MAPE (%)', title=['Hold out session', 'Hold out group and session'][i],
               ylim=[(7,14),(5,40)][i], yticks=[[8,10,12,14],[10,20,30,40]][i])
    axes[0].figure.legend(*axes[0].get_legend_handles_labels(), loc='lower center', bbox_to_anchor=(.5,-.24), ncol=4, frameon=False)
    save('counts')

    _, axes = plt.subplots(1, 3, figsize=(8.4, 2.65), sharey=True)
    for i, ax in enumerate(axes, 1):
        ax.plot([0, 340], [0, 340], color='#8d9da7', lw=1, ls='--')
        ax.scatter(w[0]['median'], w[i]['median'], color=COLORS[i], alpha=.84, s=23, ec='white', lw=.4)
        ax.set(xlim=(0, 340), ylim=(0, 340), xticks=[0,100,200,300], yticks=[0,100,200,300],
               aspect='equal', title=NAMES[i], xlabel='Easy2Stake (ms)')
    axes[0].set_ylabel('Other supplier (ms)')
    save('profiles')

    _, ax = plt.subplots(figsize=(8, 2.08))
    ax.axvline(0, lw=1, color=INK)
    for i, x in enumerate(w):
        a, b = models(x)[:2]
        gain = np.array(a['folds'])[:,1] - np.array(b['folds'])[:,1]
        ax.hlines(i, min(gain), max(gain), color=COLORS[i], lw=1.5)
        ax.scatter(gain, i+np.linspace(-.19, .19, 6), color=COLORS[i], s=25, ec='white', lw=.4, zorder=3)
        ax.text(1.77, i, f'{gain.mean():+.3f}', ha='right', va='center')
    ax.set(yticks=range(4), yticklabels=NAMES, ylim=(3.5,-.5), xlim=(-3,1.81),
           xticks=range(-3,2), xlabel='Change in MAPE favouring two references (percentage points)')
    ax.grid(axis='y', visible=False)
    save('folds')

    _, ax = plt.subplots(figsize=(8, 1.85))
    limit = 4*d['comparison']['maxdiff']
    for i, gap in enumerate(d['comparison']['gap']):
        ax.barh(i, gap, color=COLORS[i], height=.47)
        ax.text(gap+1, i, f'{gap:.2f}', va='center')
    ax.axvline(limit, color=INK, ls='--', lw=1.15)
    ax.text(limit, -.62, f'Upper bound   {limit:.2f} ms', ha='center')
    ax.set(yticks=range(4), yticklabels=NAMES, xlim=(0,96), ylim=(3.5,-.6),
           xlabel='Absolute difference in warm medians (ms)')
    ax.grid(axis='y', visible=False)
    save('bound')

    _, ax = plt.subplots(figsize=(8, 2.62))
    labels = []
    for i, (name, start, end, origin) in enumerate(spec['waterfall']):
        labels.append(name)
        delta = end - start
        col = INK if name == 'Total' else (COLORS[1] if delta > 0 else '#b24937')
        ax.bar(i, delta, width=.66, bottom=start, color=col)
        if name != 'Total':
            ax.plot([i+.33, i+.67], [end]*2, lw=.8, color='#8d9da7')
        ax.text(i, max(start,end)+.025, f'{delta:+.3f}', ha='center', color=col)
    ax.set(xticks=np.arange(len(labels)), xticklabels=labels, ylabel='MAPE gain (pp)', ylim=(0,.81))
    ax.grid(axis='x', visible=False)
    save('gain')

    _, ax = plt.subplots(figsize=(8, 2.32))
    for h, ms, s, _, _, lane in spec['points']:
        ax.scatter(ms/1000, h + .20*lane, s=39, marker='o' if s == 2 else 's',
                   color=COLORS[s], lw=.5, ec='white')
    ax.set(xticks=range(1,7), yticks=range(1,7), xlim=(.98,6), ylim=(6.5,.5),
           xlabel='Response time (seconds)', ylabel='Session')
    save('slow')

    _, ax = plt.subplots(figsize=(7.6, 6.8))
    idx = spec['order']
    labels = [LABELS[j] for j in idx]
    colors = mpl.colors.ListedColormap(spec['palette'])
    bounds = [0, *spec['steps'], 450]
    mat = np.asarray(d['warm']['tcp'])[np.ix_(idx,idx)]
    im = ax.imshow(mat, cmap=colors, norm=mpl.colors.BoundaryNorm(bounds, colors.N),
                   interpolation='none')
    ax.set(xticks=range(31), xticklabels=labels, yticks=range(31), yticklabels=labels)
    ax.xaxis.tick_top()
    ax.tick_params(axis='x', rotation=90, labelsize=8.8)
    ax.tick_params(axis='y', labelsize=8.8)
    ax.grid(False)
    for n in np.cumsum(list(map(len, GEO['groups'].values())))[:-1]:
        ax.axvline(n-.5, color='white', lw=.35)
        ax.axhline(n-.5, color='white', lw=.35)
    ax.scatter([idx.index(j) for j in (25,27)], [idx.index(25)]*2, s=62, facecolors='none',
               linewidths=1.2, edgecolors='white')
    plt.colorbar(im, ax=ax, orientation='horizontal', fraction=.04, pad=.035,
                 ticks=bounds, label='TCP connection time (ms)')
    save('matrix')


def main(data, stress, output):
    d = json.loads(data.read_text())
    with stress.open() as f:
        trials = list(csv.DictReader(f))
    if (not d['frozen'] or d['original']['digest'] != PINS[ORIGINAL]
            or d['warm']['digest'] != PINS[WARM] or len(trials) != 1080
            or sum(t['exact'] == '1' for t in trials) != 595):
        raise ValueError('Paper requires the verified campaigns and archived trial design')
    paper = Path(__file__).with_name('paper.tex').resolve()
    output = output.resolve()
    with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
        tables(d, trials)
        figures(d)
        shutil.copyfile(paper, 'paper.tex')
        for _ in range(2):
            run = subprocess.run(['pdflatex', '-no-shell-escape', '-halt-on-error',
                                  '-interaction=nonstopmode', 'paper.tex'],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if run.returncode:
                raise RuntimeError(run.stdout.decode(errors='replace')[-2000:])
        for line in Path('paper.log').read_text(errors='replace').splitlines():
            if 'Overfull' in line or 'undefined references' in line:
                raise ValueError(line)
            if 'Output written' in line:
                print(line)
        shutil.copyfile('paper.pdf', output)


if __name__ == '__main__':
    main(*map(Path, sys.argv[1:]))
