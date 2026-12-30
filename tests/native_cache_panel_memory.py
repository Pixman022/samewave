"""Controlled repeated native ordinary receive batches and actual panel clear.

Linux Chromium only, loopback app entry and independent browser processes.
Read-only observers append to the exact formal app; no mocked transport,
policy, cache or writer. PSS is process-tree proportional set size, not JS
heap, peak, physical LAN, mobile capacity, or proof of allocator reclamation.
"""
import hashlib
import json
import os
from pathlib import Path
import statistics
import tempfile
import time
import uuid
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

BASE = os.getenv("LAN_ROOM_TEST_URL", "http://127.0.0.1:8765").rstrip("/")
parsed = urlsplit(BASE)
assert (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        and not parsed.username and not parsed.password and not parsed.path
        and not parsed.query and not parsed.fragment), "loopback-only fixture"
APP_BLOB = "6f5c98dd213c71a3a79a634e1cd210a5b0415e7a"
SERVER_BLOB = "5f092c2615afd9e0029e2e778f519d43bb0e018d"
MIB = 1024 * 1024
IDLE_SECONDS = 4
SAMPLE_COUNT = 3
BATCHES = 3

OBSERVER = """
window.__cachePanelObserved=()=> {
  const mirror=mirroredRoom;
  const jobs=state.jobs;
  return {
    owner: !mirror,
    mirrorConnected: mirror ? Boolean(mirror.view?.connected && !mirror.stale) : null,
    count:jobs.length, urls:jobs.filter(j=>j.url).length,
    totalVerifiedBytes:jobs.filter(j=>j.url).reduce((sum,j)=>sum+j.size,0),
    ownedBlobs:jobs.filter(j=>j.blob instanceof Blob).length,
    ownedBlobBytes:jobs.reduce((sum,j)=>sum+(j.blob?.size||0),0),
    mirrorUrls:mirror?.savedUrls.size??0,
    mirrorBlobs:mirror?.savedBlobs.size??0,
    mirrorBlobBytes:mirror ? [...mirror.savedBlobs.values()].reduce((sum,b)=>sum+b.size,0):0,
    chunks:jobs.reduce((sum,j)=>sum+(j.chunks?.length||0),0),
    settled: !state.active && state.queue.length===0 && jobs.every(j=>!j.recovering && !j.verification),
    signal:state.ws?.readyState===WebSocket.OPEN,
    peers:[...state.peers.values()].map(p=>({
      ready:peerTransferReady(p),verified:p.verified,remoteReady:p.remoteReady,
      native:p.pc instanceof RTCPeerConnection && p.channel instanceof RTCDataChannel,
      route:p.routeInfo?.code||'unavailable',channel:p.channel?.readyState||'none',
    })),
  };
};
window.__cachePanelUrls=()=> state.jobs.filter(j=>j.url).map(j=>j.url);
"""

def blob_sha(data):
    return hashlib.sha1(("blob %d\0" % len(data)).encode("ascii")+data).hexdigest()

assert blob_sha((Path(__file__).resolve().parents[1]/"server.py").read_bytes()) == SERVER_BLOB

def observe(route):
    response = route.fetch()
    source = response.body()
    assert blob_sha(source) == APP_BLOB, "exact formal app required"
    route.fulfill(response=response, body=source.decode("utf8")+OBSERVER)


def snapshot(page):
    return page.evaluate("window.__cachePanelObserved()")


def wait_native(a, b):
    for page in (a,b):
        try:
            page.wait_for_function("""() => {
              const e=window.__cachePanelObserved(), p=e.peers[0];
              return e.owner && e.signal && e.peers.length===1 && p.native &&
                p.verified && p.remoteReady && p.ready && p.channel==='open';
            }""", timeout=60000)
        except Exception:
            print("CACHE_PANEL_PATH_NOT_READY", json.dumps([snapshot(a),snapshot(b)]), flush=True)
            raise
    return [snapshot(page)["peers"][0]["route"] for page in (a,b)]


def enter(page, code):
    page.goto(BASE+"/")
    page.wait_for_function("typeof window.__cachePanelObserved==='function'")
    page.locator("#room-code-input").fill(code)
    page.locator("#enter-room").click()
    page.locator("#room-screen").wait_for(state="visible", timeout=20000)


def configure(browser, name):
    context=browser.new_context(accept_downloads=True,viewport={"width":1280,"height":850})
    context.add_init_script("localStorage.setItem('lan-room-device-name',"+json.dumps(name)+");")
    context.route("**/static/app.js", observe)
    return context


def memory_root(cdp):
    entries=cdp.send("SystemInfo.getProcessInfo")["processInfo"]
    roots=[int(p["id"]) for p in entries if p["type"]=="browser"]
    assert len(roots)==1, entries
    return roots[0], set(int(p["id"]) for p in entries)


def process_tree(root, cdp_ids):
    # Include live browser descendants and Chromium's own process enumeration.
    # Disappearing children are permitted; inaccessible live PSS is not zero.
    children={}
    for item in Path("/proc").iterdir():
        if not item.name.isdigit():
            continue
        try:
            fields=(item/"stat").read_text().rsplit(")",1)[1].split()
            children.setdefault(int(fields[1]),[]).append(int(item.name))
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    found={root}|cdp_ids
    pending=list(found)
    while pending:
        for child in children.get(pending.pop(),[]):
            if child not in found:
                found.add(child)
                pending.append(child)
    found={pid for pid in found if pid>0 and Path(f"/proc/{pid}").exists()}
    assert root in found
    return found


def pss_for(pids, root):
    values={}
    for pid in pids:
        path=Path(f"/proc/{pid}/smaps_rollup")
        try:
            record=path.read_text()
        except (FileNotFoundError, ProcessLookupError):
            if not Path(f"/proc/{pid}").exists():
                continue
            # A just-exited PID can briefly remain as a zombie.
            status=Path(f"/proc/{pid}/status")
            try:
                if any(line.startswith("State:") and "Z (zombie)" in line for line in status.read_text().splitlines()):
                    continue
            except FileNotFoundError:
                continue
            raise
        pss=next(int(line.split()[1])*1024 for line in record.splitlines() if line.startswith("Pss:"))
        values[pid]=pss
    assert root in values and sum(values.values())>0, "receiver-specific PSS not available"
    return sum(values.values())/MIB, len(values)


def sample(stage, sender_cdp, receiver_cdp):
    # Same idle and sampling window at every phase, no requested GC.
    time.sleep(IDLE_SECONDS)
    sender,receiver=[],[]
    for index in range(SAMPLE_COUNT):
        sr,si=memory_root(sender_cdp)
        rr,ri=memory_root(receiver_cdp)
        sp,rp=process_tree(sr,si),process_tree(rr,ri)
        assert sr!=rr and not sp&rp, "independent browser process ownership required"
        sender.append(pss_for(sp,sr))
        receiver.append(pss_for(rp,rr))
        if index<SAMPLE_COUNT-1:
            time.sleep(.25)
    def compact(samples):
        vals=[round(x[0],3) for x in samples]
        return {"medianMiB": round(statistics.median(vals),3), "samplesMiB":vals,
                "processCounts":[x[1] for x in samples]}
    return {"stage":stage,"idleSeconds":IDLE_SECONDS,"senderPss":compact(sender),"receiverPss":compact(receiver)}


def make_file(path, size, seed):
    # Reproducible unique data; receiver checks actual bytes independently.
    block=hashlib.sha256(str(seed).encode()).digest()*(32768)
    digest=hashlib.sha256()
    with path.open("wb") as out:
        remaining=size
        while remaining:
            data=block[:min(len(block),remaining)]
            out.write(data)
            digest.update(data)
            remaining-=len(data)
    return (path,size,digest.hexdigest())


def digest_file(path):
    digest=hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda:handle.read(MIB),b""):
            digest.update(block)
    return path.stat().st_size,digest.hexdigest()


def row(page,name):
    return page.locator("#incoming-requests .file-row").filter(has=page.get_by_text(name,exact=True))


def wait_logical(owner, mirror, count, total):
    owner.wait_for_function("""([n,bytes])=>{
       const e=window.__cachePanelObserved();
       return e.owner && e.settled && e.count===n && e.urls===n && e.ownedBlobs===n &&
        e.ownedBlobBytes===bytes && e.totalVerifiedBytes===bytes && e.chunks===0;
    }""", arg=[count,total], timeout=30000)
    mirror.wait_for_function("""([n,bytes])=>{
       const e=window.__cachePanelObserved();
       return !e.owner && e.mirrorConnected && e.settled && e.count===n &&
        e.urls===n && e.mirrorUrls===n && e.mirrorBlobs===n && e.mirrorBlobBytes===bytes &&
        e.totalVerifiedBytes===bytes;
    }""", arg=[count,total], timeout=30000)
    assert owner.locator("#incoming-requests a.download-link").count()==count
    assert mirror.locator("#incoming-requests a.download-link").count()==count
    def concise(page):
        return {k:v for k,v in snapshot(page).items() if k not in ("peers","signal")}
    return {"owner":concise(owner),"mirror":concise(mirror)}


def verified_save(page,fixture,destination):
    source,size,sha=fixture
    page.bring_to_front()
    link=row(page,source.name).locator("a.download-link")
    link.wait_for(state="visible", timeout=90000)
    with page.expect_download(timeout=90000) as info:
        link.click(timeout=15000)
    download=info.value
    assert download.suggested_filename==source.name
    download.save_as(str(destination))
    download.delete()
    assert digest_file(destination)==(size,sha), source.name
    # Compare actual file bytes in bounded 1 MiB blocks as well as SHA.
    with source.open("rb") as expected,destination.open("rb") as actual:
        for block in iter(lambda:expected.read(MIB),b""):
            assert block==actual.read(len(block)), source.name
        assert actual.read(1)==b""
    return destination,size,sha


def receive(a,owner,mirror,fixtures,root,prefix,*,share=True):
    if share:
        a.bring_to_front()
        a.locator("#send-files").set_input_files([str(f[0]) for f in fixtures])
    owner.bring_to_front()
    for fixture in fixtures:
        row(owner,fixture[0].name).get_by_role("button",name="接收",exact=True).click(timeout=20000)
    for page in (owner,mirror):
        for fixture in fixtures:
            row(page,fixture[0].name).locator("a.download-link").wait_for(state="visible",timeout=90000)
    outputs=[]
    for index,fixture in enumerate(fixtures):
        # Alternate actual download via owner and mirror, not a mocked click.
        page=owner if index%2==0 else mirror
        outputs.append(verified_save(page,fixture,root/f"{prefix}-{fixture[0].name}"))
    return outputs


def clear_panel(owner,mirror,initiator,prior_count,prior_total,outputs,*,cancel_first=False):
    initiator.bring_to_front()
    button=initiator.locator("#clear-download-cache")
    assert initiator.get_by_role("button",name="清理缓存",exact=True).count()==1
    assert initiator.locator("#incoming-requests").get_by_role("button",name="清理缓存",exact=True).count()==0
    urls=[p.evaluate("window.__cachePanelUrls()") for p in (owner,mirror)]
    assert all(len(links)==prior_count for links in urls)
    button.click(timeout=15000)
    confirm=initiator.locator("#action-confirmation")
    confirm.wait_for(state="visible")
    assert initiator.locator("#action-confirm-title").inner_text()=="清理缓存"
    assert "不能再从本页下载" in initiator.locator("#action-confirm-message").inner_text()
    if cancel_first:
        initiator.locator("#action-confirm-cancel").click()
        confirm.wait_for(state="hidden")
        wait_logical(owner,mirror,prior_count,prior_total)
        button.click()
        confirm.wait_for(state="visible")
    initiator.locator("#action-confirm-accept").click()
    confirm.wait_for(state="hidden")
    logical=wait_logical(owner,mirror,0,0)
    for page,old in zip((owner,mirror),urls):
        page.locator("#clear-download-cache").wait_for(state="hidden",timeout=15000)
        revoked=page.evaluate("""async urls=>Promise.all(urls.map(async url=>{
          try {
            const response=await fetch(url);
            if (response.body) await response.body.cancel();
            return false;
          } catch { return true; }
        }))""",old)
        assert all(revoked), "old local object URL remains readable after clear"
    for path,size,sha in outputs:
        assert digest_file(path)==(size,sha), "clear must not affect saved synthetic output"
    return logical


def run_case(p, round_no, clear):
    name="clear" if clear else "retain"
    sender=p.chromium.launch(headless=True)
    receiver=p.chromium.launch(headless=True)
    errors=[]
    try:
        sc,rc=configure(sender,"Cache sender"),configure(receiver,"Cache receiver")
        a,owner=sc.new_page(),rc.new_page()
        for page in (a,owner):
            page.on("pageerror",lambda err:errors.append(str(err)))
        code="MEM"+uuid.uuid4().hex[:10].upper()
        enter(a,code)
        enter(owner,code)
        routes=wait_native(a,owner)
        mirror=rc.new_page()
        mirror.on("pageerror",lambda err:errors.append(str(err)))
        enter(mirror,code)
        mirror.wait_for_function("() => window.__cachePanelObserved().mirrorConnected")
        assert not snapshot(mirror)["owner"], "receiver's second tab must be a mirror, not a device"
        sender_cdp=sender.new_browser_cdp_session()
        receiver_cdp=receiver.new_browser_cdp_session()
        with tempfile.TemporaryDirectory(prefix="samewave-cache-panel-") as directory:
            root=Path(directory)
            warm=make_file(root/"warm.bin",MIB+7,0)
            saved=receive(a,owner,mirror,[warm],root,"prewarm")
            wait_logical(owner,mirror,1,warm[1])
            clear_panel(owner,mirror,owner,1,warm[1],saved,cancel_first=True)
            # Both conditions prewarm and clear using exactly the same UI.
            series=[]
            retained_count=retained_bytes=0
            all_saved=[]
            first=None
            for batch in range(1,BATCHES+1):
                before=sample("before",sender_cdp,receiver_cdp)
                fixtures=[make_file(root/f"batch-{batch}-{i}.bin",32*MIB+19+i,batch*10+i) for i in range(2)]
                if first is None:
                    first=fixtures[0]
                outputs=receive(a,owner,mirror,fixtures,root,"saved")
                all_saved.extend(outputs)
                retained_count+=len(fixtures)
                retained_bytes+=sum(f[1] for f in fixtures)
                logical_saved=wait_logical(owner,mirror,retained_count,retained_bytes)
                after_save=sample("afterSave",sender_cdp,receiver_cdp)
                if clear:
                    # Exercise the true unified confirm button from both tabs.
                    initiator=owner if batch%2==1 else mirror
                    logical_end=clear_panel(owner,mirror,initiator,retained_count,retained_bytes,outputs)
                    retained_count=retained_bytes=0
                    action="owner-clear" if initiator is owner else "mirror-clear"
                else:
                    logical_end=wait_logical(owner,mirror,retained_count,retained_bytes)
                    action="no-clear"
                end=sample("afterClearOrIdle",sender_cdp,receiver_cdp)
                current_routes=wait_native(a,owner)
                record={"round":round_no,"condition":name,"batch":batch,"fileBytes":sum(f[1] for f in fixtures),
                    "verifiedDownloads":len(outputs),"digests":[f[2] for f in fixtures],
                    "action":action,"savedLogical":logical_saved,"endLogical":logical_end,
                    "before":before,"afterSave":after_save,"end":end,"routeCodes":current_routes}
                series.append(record)
                print("CACHE_PANEL_MEMORY_BATCH",json.dumps(record),flush=True)
            assert len(all_saved)==BATCHES*2
            for path,size,sha in all_saved:
                assert digest_file(path)==(size,sha)
            if clear:
                # The same original offer is still receivable after actual clearing.
                after=receive(a,owner,mirror,[first],root,"again",share=False)
                wait_logical(owner,mirror,1,first[1])
                clear_panel(owner,mirror,mirror,1,first[1],after)
                print("CACHE_PANEL_RERECEIVE",json.dumps({"round":round_no,"verified":True,"bytes":first[1]}),flush=True)
            assert not errors,errors
            result={"round":round_no,"condition":name,"nativeRoutes":routes,
                "beforeReceiverMiB":[x["before"]["receiverPss"]["medianMiB"] for x in series],
                "saveReceiverMiB":[x["afterSave"]["receiverPss"]["medianMiB"] for x in series],
                "endReceiverMiB":[x["end"]["receiverPss"]["medianMiB"] for x in series],
                "endSenderMiB":[x["end"]["senderPss"]["medianMiB"] for x in series],
                "verifiedDownloads":BATCHES*2,"logicalReleasePerBatch":clear,
                "scope":"same-host Linux Chromium, separate browser trees, actual normal RTC and panel UI"}
            print("CACHE_PANEL_MEMORY_SUMMARY",json.dumps(result),flush=True)
            return result
    finally:
        receiver.close()
        sender.close()


if __name__=="__main__":
    with sync_playwright() as p:
        # Reverse order in the second replicate; reset both processes per case.
        results=[run_case(p,round_no,clear) for round_no,order in ((1,(False,True)),(2,(True,False))) for clear in order]
    assert len(results)==4 and sum(x["verifiedDownloads"] for x in results)==24
    print("CACHE_PANEL_MEMORY_RESULT",json.dumps({"results":results,
          "sampleIdleSeconds":IDLE_SECONDS,"browserTreesDisjoint":True,
          "savedByteAndShaVerified":24,"extraRereceives":2,
          "runtimeBlob":APP_BLOB,"serverBlob":SERVER_BLOB}),flush=True)
