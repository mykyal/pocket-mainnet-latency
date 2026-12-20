"""Shared chart data for the two reading formats. All times are in milliseconds."""
from itertools import groupby


def chart_data(study, geo):
    regions = geo['regions']
    ids = [r['id'] for r in regions]
    order = [ids.index(v) for group in geo['groups'].values() for v in group]
    steps = [5, 25, 75, 125, 175, 250, 325]
    palette = ['#092C46','#105774','#117888','#24998F',
               '#63B79C','#A8D6A7','#E5E8AB','#FFE4A1']
    # Normalise the pooled training weights, keeping all 31 origins in the denominator.
    europe = {}
    for campaign in ('original', 'warm'):
        europe[campaign] = []
        for x in study[campaign]['suppliers']:
            weights = x.get('weights') or {'mean': [1/t for t in x['mean']],
                                           'median': [1/t for t in x['median']]}
            schemes = dict(inverse_mean=weights['mean'], inverse_median=weights['median'],
                           absolute_ms=[1]*len(ids))
            europe[campaign].append({k: 100*sum(v for r,v in zip(ids,w) if r.startswith('eu-'))/sum(w)
                                     for k,w in schemes.items()})

    # Display the three largest gains, Mexico and an exhaustive remainder.
    values = study['example']['gain_pp']
    mx = ids.index('mx-central-1')
    selected = sorted(range(len(values)), key=values.__getitem__, reverse=True)[:3]
    assert mx not in selected
    selected.append(mx)
    increments = [(regions[i]['label'], values[i], i) for i in selected]
    increments.append(('Other 27', sum(x for i,x in enumerate(values) if i not in selected), None))
    level, waterfall = 0, []
    for name, delta, origin in increments:
        waterfall.append([name, level, level+delta, origin])
        level += delta
    waterfall.append(['Total', 0, level, None])

    # Stagger near-coincident points vertically. Duration never shifts.
    events = []
    for s,x in enumerate(study['warm']['suppliers']):
        for i,h,k,t,_ in x['events']:
            events.append([h,t,s,i,k])
    points = []
    for _, group in groupby(sorted(events), key=lambda r:r[0]):
        group = list(group)
        lane = 0
        for j,row in enumerate(group):
            if j and row[1]-group[j-1][1] < 110:
                lane = -lane
            else:
                lane = -1 if j+1<len(group) and group[j+1][1]-row[1]<110 else 0
            points.append([*row, lane])
    return dict(europe=europe, order=order, steps=steps, palette=palette, waterfall=waterfall, points=points)

