"""Fresh-profile and short-view focus observations on the exact formal runtime.

Use two local independent signaling sites, actual browser entry + native RTC,
and an actual sender share notice. No policy override or fabricated toast.
Candidate gate: reproduced focus failures must be absent. Narrow viewport desktop
keyboard is not mobile keyboard or screen reader acceptance.
"""
import hashlib
import json
import os
from pathlib import Path
import uuid
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

BASE=os.getenv("LAN_ROOM_TEST_URL","http://127.0.0.1:8765").rstrip("/")
ALT=os.getenv("LAN_ROOM_OTHER_TEST_URL","http://127.0.0.1:8766").rstrip("/")
for url in (BASE,ALT):
    parsed=urlsplit(url)
    assert parsed.scheme=="http" and parsed.hostname in {"127.0.0.1","localhost","::1"}
    assert not parsed.username and not parsed.password and not parsed.path and not parsed.query and not parsed.fragment
assert BASE!=ALT
APP_BLOB="23d6e65f1e9365d43eced69bcad6adfd7f572ae5"
PINS={"public/app.js":APP_BLOB,"server.py":"5f092c2615afd9e0029e2e778f519d43bb0e018d",
      "public/index.html":"41fbb8f05274dd04220d5b29cd1d01dfebbfc803",
      "public/styles.css":"765663a0940c6dd391c8314b20cdf6fdb76b5f64"}
ROOT=Path(__file__).resolve().parents[1]
ART=ROOT/"artifacts"/"first-use-ui"
ART.mkdir(parents=True,exist_ok=True)

def blob_sha(data):
    return hashlib.sha1(("blob %d\0"%len(data)).encode("ascii")+data).hexdigest()

for path,sha in PINS.items():
    assert blob_sha((ROOT/path).read_bytes())==sha,path

# Passive readiness evidence only; no controller methods are replaced.
OBSERVE="""
// Pass-through scroll observer: the browser still receives exactly the
// original arguments. Distinguish our explicit scrolls from scroll anchoring.
window.__firstUseScrollByEvents=[];
{
  const nativeScrollBy=window.scrollBy;
  window.scrollBy=function(...args) {
    window.__firstUseScrollByEvents.push(args);
    return nativeScrollBy.apply(window,args);
  };
}
window.__firstUseEvidence=()=>({
  signal:state.ws?.readyState===WebSocket.OPEN,
  peers:[...state.peers.values()].map(p=>({
    name:p.name,ready:peerTransferReady(p),verified:p.verified,remoteReady:p.remoteReady,
    native:p.pc instanceof RTCPeerConnection && p.channel instanceof RTCDataChannel,
    route:p.routeInfo?.code||'unavailable',channel:p.channel?.readyState||'none'
  })),
  jobs:state.jobs.map(j=>({name:j.name,status:j.status,hasURL:!!j.url,received:j.received,size:j.size}))
});
"""

def route_observe(route):
    response=route.fetch()
    source=response.body()
    assert blob_sha(source)==APP_BLOB
    route.fulfill(response=response,body=source.decode("utf8")+OBSERVE)


def configure(browser,viewport,*,touch=False):
    args={"locale":"en-US","viewport":viewport,"accept_downloads":True,"device_scale_factor":1}
    if touch:
        args.update(is_mobile=True,has_touch=True)
    context=browser.new_context(**args)
    context.route("**/static/app.js",route_observe)
    return context


def open_home(page,base=BASE):
    page.goto(base+"/")
    page.wait_for_function("typeof window.__firstUseEvidence==='function'")
    page.locator("#home-screen").wait_for(state="visible",timeout=12000)


def set_presentation(page,screen,lang,theme):
    root=page.locator("html")
    if root.get_attribute("lang")!=lang:
        page.locator(f"#{screen}-language").click()
    if root.get_attribute("data-home-theme")!=theme:
        page.locator(f"#{screen}-theme").click()
    assert root.get_attribute("lang")==lang
    assert root.get_attribute("data-home-theme")==theme


def rename_home(page,name):
    if page.locator("#home-device-label").inner_text()!=name:
        page.locator("#edit-home-device-name").click()
        page.locator("#home-device-label").fill(name)
        page.locator("#home-device-label").press("Enter")
        assert page.locator("#home-device-label").inner_text()==name


def enter(page,code):
    page.locator("#room-code-input").fill(code)
    page.locator("#enter-room").click()
    page.locator("#room-screen").wait_for(state="visible",timeout=20000)


def wait_empty(page):
    page.wait_for_function("""() => {
      const e=window.__firstUseEvidence();
      return e.signal && e.peers.length===0;
    }""",timeout=15000)
    return {"status":page.locator("#connection-status").inner_text(),
            "instruction":page.locator("#peer-list .empty").inner_text(),
            "files":page.locator("#incoming-requests .empty").text_content()}


def waiting(page):
    status=wait_empty(page)
    assert status["status"]=="Waiting for devices",status
    assert status["instruction"]=="Open the same website on another device and enter the same pairing code.",status
    return status


def current_name(page):
    return page.locator("#my-device-label").inner_text()


def wait_native(page,peer_name):
    try:
        page.wait_for_function("""name=>{
          const e=window.__firstUseEvidence();
          const p=e.peers.find(p=>p.name===name);
          return e.signal && p?.ready && p.verified && p.remoteReady && p.native && p.channel==='open';
        }""",arg=peer_name,timeout=60000)
    except Exception:
        print("FIRST_USE_NATIVE_PATH_BLOCKED",json.dumps(page.evaluate("window.__firstUseEvidence()")),flush=True)
        raise
    return page.evaluate("name=>window.__firstUseEvidence().peers.find(p=>p.name===name).route",peer_name)


GEOMETRY="""
([screen,touch])=>{
  const w=innerWidth,h=innerHeight, issues=[], controls=[];
  const ids=screen==='home' ?
    ['home-help','home-language','home-theme','edit-home-device-name','regenerate-code','enter-room'] :
    ['room-help','room-language','room-theme','edit-device-name','copy-room-link','leave-room','share-tab','receive-tab','toggle-diagnostics','clear-download-cache'];
  const nodes=ids.map(id=>document.getElementById(id));
  if(screen==='room')nodes.push(...document.querySelectorAll('#incoming-requests .job-actions > button,#incoming-requests .job-actions > a'));
  for(const el of nodes){
    const r=el.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const label=el.id||el.textContent.trim();
    controls.push({label,x:Math.round(r.x*10)/10,width:Math.round(r.width*10)/10,height:Math.round(r.height*10)/10});
    if(r.left < -1 || r.right > w+1)issues.push(label+': horizontal clipping');
    if(touch && (r.width<43.9||r.height<43.9))issues.push(label+': below 44px target');
  }
  if(document.documentElement.scrollWidth>w+1)issues.push('document horizontal overflow');
  if(screen==='home'){
    const r=document.getElementById('enter-room').getBoundingClientRect();
    if(r.top<0||r.bottom>h+1)issues.push('pairing action outside first viewport');
    for(const el of document.querySelectorAll('.home-intro h1,.home-intro p')){
      const r=el.getBoundingClientRect();
      if(r.left<0||r.right>w+1)issues.push('intro horizontal clipping');
      if(el.scrollHeight>el.clientHeight+1 && ['hidden','clip'].includes(getComputedStyle(el).overflowY))
        issues.push('intro vertical clipping');
    }
  }
  return {width:w,height:h,documentWidth:document.documentElement.scrollWidth,controls,issues};
}
"""

def matrix(page,screen):
    report=[]
    for width,height in ((320,720),(390,844)):
        page.set_viewport_size({"width":width,"height":height})
        for lang,theme in (("zh-CN","light"),("en","light"),("en","dark"),("zh-CN","dark")):
            set_presentation(page,screen,lang,theme)
            page.evaluate("window.scrollTo(0,0)")
            # Wait a frame for responsive styles and dynamic language update.
            page.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
            result=page.evaluate(GEOMETRY,[screen,True])
            result.update({"screen":screen,"lang":lang,"theme":theme})
            report.append(result)
            if width==320 or result["issues"]:
                page.screenshot(path=str(ART/f"{screen}-{width}-{lang}-{theme}.png"),animations="disabled")
            print("FIRST_USE_MATRIX",json.dumps(result),flush=True)
    return report


def row(page,index):
    return page.locator("#incoming-requests .file-row").filter(
        has=page.get_by_text(f"ui-review-{index:02}.txt",exact=True))


def receive_four(page):
    page.locator("#receive-tab").click()
    for i in range(1,11):
        row(page,i).wait_for(state="visible",timeout=20000)
    for i in range(1,5):
        row(page,i).locator(".job-actions > button").click(timeout=10000)
    for i in range(1,5):
        row(page,i).locator("a.download-link").wait_for(state="visible",timeout=30000)
    jobs=page.evaluate("window.__firstUseEvidence().jobs")
    assert len(jobs)==4 and all(j["hasURL"] and j["size"]==j["received"] for j in jobs),jobs
    return jobs


def save_once(page,index,payload):
    action=row(page,index).locator("a.download-link")
    with page.expect_download(timeout=30000) as info:
        action.click()
    d=info.value
    assert d.suggested_filename==f"ui-review-{index:02}.txt"
    saved=Path(d.path()).read_bytes()
    assert saved==payload and hashlib.sha256(saved).digest()==hashlib.sha256(payload).digest()
    d.delete()
    assert action.is_visible(),"ordinary Save retains the verified download"
    return {"bytes":len(saved),"sha256":hashlib.sha256(saved).hexdigest(),
            "rowAfterSave":row(page,index).locator(".transfer-status").text_content()}


FOCUS_GEOMETRY="""
()=>{
  const el=document.activeElement, row=el?.closest('.file-row');
  if(!row) {
    const header=document.querySelector('.site-header'), hr=header.getBoundingClientRect();
    return {rowName:null,action:el?.id||el?.tagName,focusVisible:!!el?.matches(':focus-visible'),
      viewport:{width:innerWidth,height:innerHeight},scrollY,
      header:{top:Math.round(hr.top*10)/10,bottom:Math.round(hr.bottom*10)/10},
      sticky:getComputedStyle(header).position==='sticky',
      toastVisible:!document.getElementById('toast').hidden};
  }
  const rect=el.getBoundingClientRect(), header=document.querySelector('.site-header'),
    hr=header.getBoundingClientRect(), sticky=getComputedStyle(header).position==='sticky',
    shown=!document.getElementById('toast').hidden;
  let visible={left:Math.max(0,rect.left),top:Math.max(0,rect.top),
    right:Math.min(innerWidth,rect.right),bottom:Math.min(innerHeight,rect.bottom)};
  for(let a=el.parentElement;a && a!==document.body&&a!==document.documentElement;a=a.parentElement){
    const s=getComputedStyle(a), r=a.getBoundingClientRect();
    if(/auto|scroll|hidden|clip/.test(s.overflowX)){
      visible.left=Math.max(visible.left,r.left);visible.right=Math.min(visible.right,r.right);
    }
    if(/auto|scroll|hidden|clip/.test(s.overflowY)){
      visible.top=Math.max(visible.top,r.top);visible.bottom=Math.min(visible.bottom,r.bottom);
    }
  }
  const width=Math.max(0,visible.right-visible.left),height=Math.max(0,visible.bottom-visible.top);
  const visibleArea=width*height;
  const overlap=sticky&&shown ? Math.max(0,Math.min(visible.right,hr.right)-Math.max(visible.left,hr.left))
    *Math.max(0,Math.min(visible.bottom,hr.bottom)-Math.max(visible.top,hr.top)):0;
  let targets=0,samples=0;
  if(visibleArea>0) for(const fx of [.2,.5,.8])for(const fy of [.2,.5,.8]){
    const node=document.elementFromPoint(visible.left+width*fx,visible.top+height*fy);
    samples++;if(node===el||el.contains(node))targets++;
  }
  const s=getComputedStyle(el);
  const box=r=>({top:Math.round(r.top*10)/10,bottom:Math.round(r.bottom*10)/10,
      left:Math.round(r.left*10)/10,right:Math.round(r.right*10)/10});
  return {rowName:row.querySelector('strong').textContent,action:el.textContent.trim(),
    viewport:{width:innerWidth,height:innerHeight},rect:box(rect),header:box(hr),scrollY,
    sticky,toastVisible:shown,focusVisible:el.matches(':focus-visible'),outline:s.outlineStyle,
    visibleArea:Math.round(visibleArea),notCoveredArea:Math.round(visibleArea-overlap),
    hitTargets:targets,hitSamples:samples,fullyObscuredByHeader:sticky&&shown&&visibleArea>0&&overlap>=visibleArea-1&&targets===0};
}
"""


def settle_frames(page):
    page.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")


def focused(page):
    return page.evaluate(FOCUS_GEOMETRY)


def focus_case(sender,page,index,tag):
    # Real keyboard navigation from previous control, then user-like scroll
    # to an in-view target near the upper edge before any notice.
    page.locator("#toast").wait_for(state="hidden",timeout=10000)
    previous=row(page,index-1).locator(".job-actions > button,.job-actions > a")
    previous.focus()
    page.keyboard.press("Tab")
    target=f"ui-review-{index:02}.txt"
    assert focused(page)["rowName"]==target,focused(page)
    page.evaluate("""() => {
      const r=document.activeElement.getBoundingClientRect();
      window.scrollTo({top:window.scrollY+r.top-12,behavior:'instant'});
    }""")
    page.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
    before=focused(page)
    assert before["rowName"]==target and before["rect"]["top"]>=-1 and before["rect"]["top"]<55,before
    assert before["hitTargets"]>0 and before["focusVisible"] and not before["toastVisible"],before
    page.screenshot(path=str(ART/f"focus-{tag}-before.png"),animations="disabled")
    scroll_count_before=page.evaluate("window.__firstUseScrollByEvents.length")

    # Normal product notice caused by a real peer sharing one harmless file.
    # No direct calls to notify/showToast, no fake arrival or layout mutations.
    sender.locator("#send-files").set_input_files({
        "name":f"ui-notice-{tag}.txt","mimeType":"text/plain","buffer":f"notice {tag}".encode()})
    page.wait_for_function("""() => {
      const text=document.getElementById('toast-message').textContent;
      return !document.getElementById('toast').hidden &&
        (/分享了 1 个文件/.test(text)||/shared 1 file/.test(text)) &&
        getComputedStyle(document.querySelector('.site-header')).position==='sticky';
    }""",timeout=12000)
    settle_frames(page)
    beforeBring=focused(page)
    page.bring_to_front()
    settle_frames(page)
    during=focused(page)
    page.screenshot(path=str(ART/f"focus-{tag}-during.png"),animations="disabled")
    page.keyboard.press("Tab")
    settle_frames(page)
    forward=focused(page)
    page.screenshot(path=str(ART/f"focus-{tag}-tab.png"),animations="disabled")
    page.keyboard.press("Shift+Tab")
    settle_frames(page)
    backward=focused(page)
    page.screenshot(path=str(ART/f"focus-{tag}-shift-tab.png"),animations="disabled")
    assert all(x.get("toastVisible") for x in (during,forward,backward)),(during,forward,backward)
    expected_forward=f"ui-review-{index+1:02}.txt"
    remains=all(x.get("rowName")==target and x.get("action")==before["action"] for x in (beforeBring,during))
    navigation=forward.get("rowName")==expected_forward and backward.get("rowName")==target
    def fully_visible(e):
        return (e.get("rowName") and e["focusVisible"] and e["visibleArea"]>0 and
                e["notCoveredArea"]==e["visibleArea"] and
                e["hitTargets"]==e["hitSamples"]==9 and
                e["rect"]["top"]>=e["header"]["bottom"]-1 and
                e["rect"]["bottom"]<=e["viewport"]["height"]+1)
    during_scrolls=page.evaluate("window.__firstUseScrollByEvents.slice(%d)"%scroll_count_before)
    scroll_count_during=page.evaluate("window.__firstUseScrollByEvents.length")
    page.locator("#toast").wait_for(state="hidden",timeout=10000)
    settle_frames(page)
    after_hide=focused(page)
    page.screenshot(path=str(ART/f"focus-{tag}-after-hide.png"),animations="disabled")
    scroll_count_after=page.evaluate("window.__firstUseScrollByEvents.length")
    record={"tag":tag,"focusRetained":remains,"tabNavigationExpected":navigation,"before":before,
            "beforeBringToFront":beforeBring,"during":during,"tab":forward,"shiftTab":backward,
            "afterHide":after_hide,"scrollByDuringToast":during_scrolls,
            "noExplicitScrollAfterHide":scroll_count_after==scroll_count_during}
    record["allKeyboardActionsFullyVisible"]=all(fully_visible(e) for e in (during,forward,backward))
    record["obscuredStages"]=[stage for stage in ("during","tab","shiftTab")
                            if record[stage].get("fullyObscuredByHeader")]
    record["finding"]=not (remains and navigation and record["allKeyboardActionsFullyVisible"] and
        record["noExplicitScrollAfterHide"] and after_hide.get("rowName")==target and
        after_hide.get("hitTargets",0)>0 and not after_hide.get("toastVisible"))
    print("FIRST_USE_STICKY_FOCUS_OBSERVATION",json.dumps(record),flush=True)
    assert not record["finding"],record
    return record


def run(browser):
    errors=[]
    rc=configure(browser,{"width":320,"height":720},touch=True)
    sc=configure(browser,{"width":1280,"height":850})
    kc=configure(browser,{"width":390,"height":360})
    receiver,sender,key=rc.new_page(),sc.new_page(),kc.new_page()
    for page in (receiver,sender,key):
        page.on("pageerror",lambda e:errors.append(str(e)))
    # Genuine fresh English-preferring profile, no localStorage seed.
    open_home(receiver)
    assert receiver.evaluate("navigator.language")=="en-US"
    initial=receiver.evaluate("""() => ({lang:document.documentElement.lang,
          stored:localStorage.getItem('orbit-pair-language'),locale:navigator.language})""")
    assert initial=={"lang":"zh-CN","stored":None,"locale":"en-US"},initial
    globe=receiver.get_by_role("button",name="Switch to English",exact=True)
    assert globe.is_visible()
    assert globe.get_attribute("title")=="Switch to English"
    assert globe.locator("svg[data-lucide='globe']").count()==1
    receiver.screenshot(path=str(ART/"fresh-English-locale-Chinese.png"),animations="disabled")
    globe.click()
    assert receiver.locator("html").get_attribute("lang")=="en"
    assert receiver.locator("#entry-button-label").inner_text()=="Start pairing"
    assert receiver.evaluate("localStorage.getItem('orbit-pair-language')")=="en"
    receiver.reload()
    receiver.wait_for_function("typeof window.__firstUseEvidence==='function'")
    assert receiver.locator("html").get_attribute("lang")=="en"
    # A second actual page under the same origin/profile must also persist it.
    same_profile=rc.new_page()
    open_home(same_profile)
    assert same_profile.locator("html").get_attribute("lang")=="en"
    same_profile.close()
    print("FIRST_USE_LANGUAGE",json.dumps({"initial":initial,"accessibleGlobe":True,
            "toggle":True,"reloadPreserved":True,"sameProfileNewTabPreserved":True}),flush=True)
    home=matrix(receiver,"home")
    set_presentation(receiver,"home","en","light")
    code="UI"+uuid.uuid4().hex[:10].upper()
    rename_home(receiver,"UI mobile")
    enter(receiver,code)
    first_wait=waiting(receiver)
    set_presentation(receiver,"room","zh-CN","light")
    assert receiver.locator("#peer-list .empty").inner_text()=="在其他设备打开同一网站地址，输入相同配对码。"
    receiver.screenshot(path=str(ART/"different-site-waiting-zh.png"),animations="disabled")
    set_presentation(receiver,"room","en","light")
    open_home(sender,ALT)
    assert sender.locator("html").get_attribute("lang")=="zh-CN"
    assert sender.evaluate("localStorage.getItem('orbit-pair-language')") is None
    set_presentation(sender,"home","en","light")
    rename_home(sender,"UI sender")
    enter(sender,code)
    second_wait=waiting(sender)
    assert waiting(receiver)==first_wait
    assert sender.locator("#room-name").inner_text()==receiver.locator("#room-name").inner_text()==code
    receiver.screenshot(path=str(ART/"different-site-waiting.png"),animations="disabled")
    # Correct the address, not the code: a fresh site origin has its own preference.
    sender.locator("#leave-room").click()
    sender.locator("#home-screen").wait_for(state="visible")
    open_home(sender,BASE)
    assert sender.locator("html").get_attribute("lang")=="zh-CN"
    assert sender.evaluate("localStorage.getItem('orbit-pair-language')") is None
    rename_home(sender,"UI sender")
    enter(sender,code)
    r_name,s_name=current_name(receiver),current_name(sender)
    routes=[wait_native(receiver,s_name),wait_native(sender,r_name)]
    receiver.wait_for_function("document.getElementById(\x27connection-status\x27).textContent===\x27Direct transfer ready\x27")
    status=receiver.locator("#connection-status").inner_text()
    assert status=="Direct transfer ready",status
    print("FIRST_USE_SAME_SITE",json.dumps({"differentSiteWaiting":[first_wait,second_wait],
       "sameSiteStatus":status,"nativeRoutes":routes,"languageOriginLocal":True}),flush=True)

    payloads={i:f"Synthetic first-use review sample {i:02}\n".encode() for i in range(1,11)}
    sender.locator("#send-files").set_input_files([
        {"name":f"ui-review-{i:02}.txt","mimeType":"text/plain","buffer":b} for i,b in payloads.items()])
    receiver_jobs=receive_four(receiver)
    saved=save_once(receiver,1,payloads[1])
    assert "Ready to save" in saved["rowAfterSave"],saved
    receiver.locator("#toast").wait_for(state="hidden",timeout=10000)
    room=matrix(receiver,"room")
    set_presentation(receiver,"room","en","light")

    # Actual room entry on a separate desktop Chromium context, with a short
    # narrow viewport for keyboard/focus; not a real phone keyboard test.
    open_home(key)
    rename_home(key,"UI keyboard")
    enter(key,code)
    k_name=current_name(key)
    wait_native(key,s_name)
    wait_native(sender,k_name)
    receive_four(key)
    key.locator("#toast").wait_for(state="hidden",timeout=10000)
    if key.locator("#peer-list").is_visible():
        key.locator("#toggle-peer-list").click()
    key.set_viewport_size({"width":390,"height":360})
    cases=[focus_case(sender,key,2,"save-zh-light")]
    key.locator("#toast").wait_for(state="hidden",timeout=10000)
    set_presentation(key,"room","en","dark")
    cases.append(focus_case(sender,key,6,"receive-en-dark"))
    # The preserved Receive node must still invoke the current real action
    # once. After the pending action becomes a job, the old node is retired.
    assert focused(key)["rowName"]=="ui-review-06.txt"
    key.evaluate("window.__oldPendingButton=document.activeElement")
    key.keyboard.press("Enter")
    row(key,6).locator("a.download-link").wait_for(state="visible",timeout=30000)
    assert key.evaluate("!window.__oldPendingButton.isConnected && document.activeElement===document.body")
    assert len([j for j in key.evaluate("window.__firstUseEvidence().jobs") if j["name"]=="ui-review-06.txt"])==1
    pending_saved=save_once(key,6,payloads[6])
    assert "Ready to save" in pending_saved["rowAfterSave"]
    key.locator("#toast").wait_for(state="hidden",timeout=10000)
    # Deletion of a focused pending file must retain the established safe
    # fallback (no ghost control, no unexpected request to another file).
    row(key,7).locator(".job-actions > button").focus()
    key.keyboard.press("Tab")
    assert focused(key)["rowName"]=="ui-review-08.txt",focused(key)
    key.evaluate("window.__withdrawnPendingButton=document.activeElement")
    sender.locator("#sent-files .file-row").filter(
        has=sender.get_by_text("ui-review-08.txt",exact=True)).locator("button").click()
    row(key,8).wait_for(state="detached",timeout=15000)
    assert key.evaluate("!window.__withdrawnPendingButton.isConnected && document.activeElement===document.body")
    assert all(j["name"]!="ui-review-08.txt" for j in key.evaluate("window.__firstUseEvidence().jobs"))
    print("FIRST_USE_PENDING_ACTION_RESULT",json.dumps({"keyboardReceiveVerified":pending_saved,
           "oldPendingRetired":True,"withdrawnPendingFocusReleased":True}),flush=True)
    # Ordinary pointer Save is not a keyboard focus request. Only test the
    # browser-observed modality; a pointer-focused button must not initiate
    # our keyboard-specific automatic scroll.
    key.locator("#toast").wait_for(state="hidden",timeout=10000)
    save_once(key,3,payloads[3])
    pointer=focused(key)
    pointer_guard={"observedPointerSaveFocus":pointer.get("rowName")=="ui-review-03.txt" and not pointer.get("focusVisible")}
    if pointer_guard["observedPointerSaveFocus"]:
        key.evaluate("""() => {
            const r=document.activeElement.getBoundingClientRect();
            window.scrollTo({top:window.scrollY+r.top-12,behavior:'instant'});
        }""")
        settle_frames(key)
        count=key.evaluate("window.__firstUseScrollByEvents.length")
        sender.locator("#send-files").set_input_files({
            "name":"ui-notice-pointer.txt","mimeType":"text/plain","buffer":b"pointer notice"})
        key.wait_for_function("""() => !document.getElementById('toast').hidden &&
            /shared 1 file/.test(document.getElementById('toast-message').textContent)""",timeout=12000)
        settle_frames(key)
        pointer_guard["noKeyboardScrollForPointer"]=key.evaluate("window.__firstUseScrollByEvents.length")==count
        assert pointer_guard["noKeyboardScrollForPointer"],pointer_guard
    print("FIRST_USE_POINTER_SCROLL_GUARD",json.dumps(pointer_guard),flush=True)
    assert len(home)==len(room)==8 and len(cases)==2
    assert not errors,errors
    results={"runtimePins":PINS,"homeRoomChecks":len(home)+len(room),
             "geometryIssues":[x for x in home+room if x["issues"]],
             "pendingKeyboardSave":pending_saved,"deletedPendingFocusReleased":True,"pointerGuard":pointer_guard,
             "sameSiteStatus":status,"verifiedSave":saved,"actualNativeRoutes":routes,
             "focusCases":cases,
             "scope":"same-host actual local app entry and RTC; touch emulation and desktop short viewport, not phone/OS picker/physical LAN"}
    assert not results["geometryIssues"],results["geometryIssues"]
    print("FIRST_USE_UI_OBSERVATION_RESULT",json.dumps(results),flush=True)
    (ART/"observations.json").write_text(json.dumps(results,indent=2,ensure_ascii=False),encoding="utf8")
    kc.close();sc.close();rc.close()


if __name__=="__main__":
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        try:
            run(browser)
        finally:
            browser.close()
