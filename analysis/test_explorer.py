"""Optional browser regression test (requires Playwright and Chromium)."""
import argparse, pathlib, json
from playwright.sync_api import sync_playwright
p=argparse.ArgumentParser();p.add_argument('html',type=pathlib.Path);p.add_argument('--chromium',default='/usr/bin/chromium');p.add_argument('--output',type=pathlib.Path);p.add_argument('--screenshot',type=pathlib.Path);a=p.parse_args()
with sync_playwright() as pw:
 browser=pw.chromium.launch(executable_path=a.chromium,args=['--no-sandbox']);ctx=browser.new_context(viewport={'width':1440,'height':1000},accept_downloads=True,offline=True);page=ctx.new_page();errors=[];requests=[];page.on('pageerror',lambda e:errors.append(str(e)));page.on('request',lambda r:requests.append(r.url) if r.url.startswith(('http:','https:')) else None);page.set_content(a.html.read_text());page.locator('h1').wait_for();assert page.locator('h1').inner_text()=='A European-centred latency fingerprint';assert page.locator('.kpi').first.inner_text()=='4,464'
 if a.screenshot:page.screenshot(path=str(a.screenshot),full_page=True)
 states=0
 for s in range(3):
  page.select_option('#supplier',str(s))
  for k in range(1,4):
   page.select_option('#k',str(k))
   for w in [-1,0,1,2,3,4,5]:
    page.select_option('#window',str(w));assert page.locator('.kpi').count()>=5;states+=1
 for t in ['World map','RTT matrix','Optimisation','Uncertainty','Diagnostics','Evidence']:
  page.get_by_role('tab',name=t,exact=True).click();assert page.locator('#main h1').count()==1 and page.locator('#main').inner_text().strip()
  if t=='World map':
   for m in ['residual','stability','latency']:
    page.select_option('#metric',m);assert page.locator('svg [data-region]').count()==31
   page.locator('tr[data-region="1"]').click();assert 'Hong Kong' in page.locator('.details').first.inner_text() or 'Hong Kong' in page.locator('h2').first.inner_text()
  if t=='RTT matrix':
   assert page.locator('rect[data-cell]').count()==961;page.select_option('#originSel','0');page.select_option('#destSel','8');assert page.locator('#destSel').input_value()=='8';page.locator('rect[data-cell="2,3"]').click();assert page.locator('#originSel').input_value()=='2' and page.locator('#destSel').input_value()=='3'
  if t=='Optimisation': assert 'MILP at continuous-optimal' in page.locator('#main').inner_text()
  if t=='Uncertainty':assert 'Conditional K=1 reference stability' in page.locator('#main').inner_text()
  if t=='Diagnostics':assert 'Two-site routing mixture' in page.locator('#main').inner_text()
 with page.expect_download() as d:page.locator('#export').click()
 text=pathlib.Path(d.value.path()).read_text();assert len(text.splitlines())==32 and 'assigned_reference' in text and 'nodefleet' in text
 page.set_viewport_size({'width':390,'height':844});page.get_by_role('tab',name='Overview',exact=True).click();assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1');page.get_by_role('tab',name='RTT matrix',exact=True).click();assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
 assert not errors,errors;assert not requests,requests
 result=dict(status='PASS',supplier_k_session_states=states,views=7,matrix_cells=961,export_rows=31,mobile_width=390,javascript_errors=errors,network_requests=requests,browser=browser.version);browser.close()
 if a.output:a.output.write_text(json.dumps(result,indent=2)+'\n')
 print(result)
