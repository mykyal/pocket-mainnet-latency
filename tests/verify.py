"""Pin report-specific claims independently of the templates."""
from pathlib import Path
import json
import sys
import numpy as np

d=json.loads(Path(sys.argv[1] if len(sys.argv)>1 else 'build/results.json').read_text())
w=d['warm']['suppliers']
def check(actual, expected, tol=.0051):
    np.testing.assert_allclose(actual,expected,atol=tol,rtol=0)
check(d['frozen'],True)
check([x['slow'] for x in w],[0,0,18,3])
check([min(x['median']) for x in w],[7.32,8.13,13.78,33.26])
check(d['comparison']['reduction'],67.00)
check(d['comparison']['lower'],93)
check([x['median'][1] for x in w],[313.95,313.74,260.44,213.31])
check(4*d['comparison']['maxdiff'],56.38)
check([x['checks']['past']['mape'] for x in w],[2.34,2.23,2.77,3.37])
check([[m['mape'] for m in x['models']['inverse_mean']] for x in w],
      [[9.01,11.30,13.03],[9.01,11.29,12.98],[8.23,10.00,12.19],[8.94,8.27,8.79]])
check([[m['blocked']['mape'] for m in x['models']['inverse_mean']] for x in w],
      [[9.20,21.86,36.74],[9.25,21.79,35.48],[14.66,26.70,27.76],[11.48,11.23,17.81]])
check([x['models']['absolute_ms'][0]['sites'][0] for x in w],[22,22,22,28])
check([x['models']['inverse_mean'][0]['sites'][0] for x in w],[16,16,16,27])
check(sum(x['correct']==6 for x in d['calibration']),29)
check(sum(x['correct']==6 for x in d['reverse_calibration']),27)
for i, x in enumerate(w):
    check([a[0] for a in x['models']['inverse_mean'][0]['selected']],x['checks']['fastest'])
ex=d['example']
q=w[3]
check([ex['training_mean'],ex['training_median']],[62.637,62.352],.00051)
check([v['prediction'] for v in ex['mexico']],[86.807,31.789],.00051)
check([v['tcp'] for v in ex['mexico']],[np.median(ex['virginia_samples']),d['warm']['tcp_sessions'][0][25][25]],1e-8)
check(np.median(q['raw'][0][25]),59.5462085,1e-8)
check(np.array(ex['gain_pp'])[[29,9,30,25]],[.264,.218,.140,-.137],.00051)
k1,k2=q['models']['inverse_mean'][:2]
check(sum(ex['gain_pp']),k1['mape']-k2['mape'],1e-8)
check([k1['folds'][0][1],k2['folds'][0][1]],[9.45,8.66])

# Recalculate each score from the held cells, including the shorter Osaka session.
for i, x in enumerate(w):
    obs = np.asarray(x['sessions'], float)
    mask = np.array(x['eligible'])
    check(mask.sum(),185)
    check(np.argmin(obs, axis=1),[np.argmin(x['median'])]*6)
    for models in x['models'].values():
        for model in models:
            for fit in (model,model['blocked']):
                pred = np.asarray(fit['predictions'], float)
                check(np.isfinite(pred),mask)
                err = abs(pred-obs)
                scores = np.array([np.nanmean(err,1),100*np.nanmean(err/obs,1)]).T
                check(scores,fit['folds'],1e-7)
                check(scores.mean(0),[fit['mae'],fit['mape']],1e-7)
    c=x['checks']
    for metric in ('mae','mape'):
        if not all(c['past'][metric] < m[metric] for m in c['forward']):
            raise AssertionError('Forecast ordering changed')
    delta=np.diff(np.array(c['omitted'])[:,:,1],axis=1).ravel()
    check([np.sum(delta>1e-6),np.sum(abs(delta)<=1e-6),np.sum(delta < -1e-6)],
          [0,0,31] if x is q else [26,4,1])
    check([m[1] for m in c['omitted'][20]], # Spain out
          [[8.96,8.80],[8.90,8.71],[8.16,7.82],[9.08,8.36]][i])
check([x['checks']['spain'][1] for x in w],[84.86,84.24,75.42,5.47])
check(d['comparison']['gap'],[85.38,83.77,86.23,7.54])
check([x['time_share'] for x in w],[0,0,19.48,1.99])
check([x['trimmed_shift'] for x in w],[0,0,.955,.162],.00051)
check([x['checks']['past']['mae'] for x in w],[3.57,2.94,4.01,5.22])
check(w[2]['models']['inverse_median'][0]['blocked']['mape'],10.98)
check([k1['blocked']['mape']-k2['blocked']['mape'],
       q['checks']['dropThree'][0]['mape']-q['checks']['dropThree'][1]['mape']],
      [.246,.017],.00051)
check(sum(a['scores'][0][1]-a['scores'][1][1]>1e-6 for a in d['calibration']),5)
hk = [np.array(x['raw'],float)[:,1].ravel() for x in w]
check([hk[2].min(),hk[2].max(),min(*hk[0],*hk[1])],[256.12,300.15,306.26])
check(np.sum(np.array(w[1]['hk_values']['block']) < w[2]['hk_values']['block']),12)
print('Verified published results and recomputed all warm fold scores.')
