"""Native browser RTC transport tests, on a single CI host.

The isolated data-plane test uses real RTCPeerConnection/RTCDataChannel,
production framing/credit/checksum/writer modules, and a disposable OPFS
file. It deliberately does NOT represent a product-authorized network path.
The separate full-app attempt never replaces stats, readiness or route
checks in its ordinary tests. The targeted recovery case downgrades only the
old native sender's observed pair state; replacement approval is unmodified.
A separate native integration injects a negative controller result (no ICE
change) after a verified path check, to test replacement when Chrome uses host/host.
A policy-blocked same-host run remains BLOCKED, not a LAN pass.
"""
import hashlib
import json
import os
import statistics
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

BASE = os.getenv("LAN_ROOM_TEST_URL", "http://127.0.0.1:8765")
base_url = urlsplit(BASE)
if (base_url.scheme not in {"http", "https"} or base_url.hostname not in {"127.0.0.1", "::1", "localhost"}
        or base_url.username is not None or base_url.password is not None
        or base_url.path not in {"", "/"} or base_url.query or base_url.fragment):
    raise SystemExit("Native RTC QA requires a loopback origin")
BASE = BASE.rstrip("/")
SIZE = 33 * 1024 * 1024 + 19
EXPECTED = hashlib.sha256(b"S" * (SIZE - 1) + b"{").hexdigest()

DATA_PLANE = """async ({size, expected}) => {
  const {encodeStreamFrame,decodeStreamFrame,createStreamSendWindow,
    STREAM_CHUNK_BYTES:C,STREAM_WINDOW_BYTES:W,STREAM_HEADER_BYTES:H}
    = await import('/static/stream-protocol.js');
  const {createStreamReceiver}=await import('/static/stream-receive.js');
  const {createIncrementalSha256}=await import('/static/checksum.js');
  const {inspectSelectedPath}=await import('/static/route-policy.js');
  const a=new RTCPeerConnection({iceServers:[]});
  const b=new RTCPeerConnection({iceServers:[]});
  const outgoing=a.createDataChannel('rtc-test',{ordered:true});
  let incoming, receiver, error=null, frames=0;
  const root=await navigator.storage.getDirectory();
  const name='rtc-native-fixture.bin';
  const file=await root.getFileHandle(name,{create:true});
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function until(check, label, ms=30000){
    const end=performance.now()+ms;
    while(!check()){
      if(error)throw error;
      if(performance.now()>end)throw Error(label+' timed out');
      await sleep(10);
    }
    if(error)throw error;
  }
  const sender=createStreamSendWindow(size);
  const sha=createIncrementalSha256();
  try {
    const writer=await file.createWritable({keepExistingData:false,mode:'exclusive'});
    receiver=createStreamReceiver({size,writable:writer,onWritten:written=>{
      incoming.send(JSON.stringify({kind:'credit',attempt:1,written}));
    }});
    outgoing.onmessage=event=>{
      try{
        const msg=JSON.parse(event.data);
        if(msg.kind!=='credit'||msg.attempt!==1||!sender.acknowledge(msg.written))
          throw Error('invalid native-channel credit');
      }catch(err){error=err;}
    };
    b.ondatachannel=event=>{
      incoming=event.channel;
      incoming.binaryType='arraybuffer';
      incoming.onmessage=event=>{
        try{
          if(typeof event.data==='string'){
            const msg=JSON.parse(event.data);
            if(msg.kind!=='end'||msg.attempt!==1)throw Error('invalid native-channel terminal');
            void receiver.finish(msg.sha256);
          } else {
            const payload=decodeStreamFrame(event.data,1);
            if(!payload||!receiver.push(payload))throw Error('native frame rejected');
            frames++;
          }
        }catch(err){error=err;void receiver.cancel();}
      };
    };
    // Non-trickle negotiation of real browser candidates. No STUN/TURN.
    await a.setLocalDescription(await a.createOffer());
    await until(()=>a.iceGatheringState==='complete','offer ICE gathering');
    await b.setRemoteDescription(a.localDescription);
    await b.setLocalDescription(await b.createAnswer());
    await until(()=>b.iceGatheringState==='complete','answer ICE gathering');
    await a.setRemoteDescription(b.localDescription);
    await until(()=>outgoing.readyState==='open'&&incoming?.readyState==='open','native data channel');
    if(!(outgoing instanceof RTCDataChannel)||!(incoming instanceof RTCDataChannel)||
      !outgoing.ordered||!incoming.ordered)throw Error('not an ordered native RTC channel');
    const routeA=await inspectSelectedPath(a,{channelOpen:true});
    const routeB=await inspectSelectedPath(b,{channelOpen:true});
    const started=performance.now();
    for(let offset=0;offset<size;offset+=C){
      const len=Math.min(C,size-offset);
      await until(()=>sender.credit>=len&&outgoing.bufferedAmount+len+H<=W,'native send credit');
      const bytes=new Uint8Array(len).fill(83);
      if(offset+len===size)bytes[len-1]=123;
      sha.update(bytes);
      sender.recordSent(len);
      outgoing.send(encodeStreamFrame(1,bytes.buffer));
    }
    if(sha.hex()!==expected)throw Error('sender digest mismatch');
    outgoing.send(JSON.stringify({kind:'end',attempt:1,sha256:expected}));
    await until(()=>receiver.phase==='saved'||receiver.phase==='failed'||receiver.phase==='cancelled',
      'verified native write',60000);
    const done=await receiver.result;
    if(done.status!=='saved')throw Error('native writer did not commit: '+done.reason);
    const saved=await file.getFile();
    const actual=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',await saved.arrayBuffer())),
      n=>n.toString(16).padStart(2,'0')).join('');
    if(error)throw error;
    return {bytes:saved.size,digest:actual,frames,peakPending:done.peakPending,
      written:done.written,elapsedMs:Math.round(performance.now()-started),
      native:true,ordered:true,routeCodes:[routeA.code,routeB.code],
      scope:'same-host native RTC + production stream helpers; not application path approval'};
  } finally {
    if(receiver)await receiver.cancel();
    a.close();b.close();
    await root.removeEntry(name);
  }
}"""

# Only observe production controller state. The mock file picker returns an
# actual browser OPFS handle; no mutation of RTC, stats, readiness or route.
INSTRUMENT = """
window.__rtcEvidence=()=>({
  peers:[...state.peers.values()].map(p=>({
    ready:p.ready,verified:p.verified,remoteReady:p.remoteReady,
    connection:p.pc.connectionState,ice:p.pc.iceConnectionState,
    channel:p.channel?.readyState||'none',
    native:p.pc instanceof RTCPeerConnection && p.channel instanceof RTCDataChannel,
    route:p.routeInfo?.code||'unavailable',attempt:p.attempt
  })),
  signal:state.ws?.readyState===WebSocket.OPEN,
  jobs:state.jobs.length,offers:state.offers.size
});
window.__rtcExitView=()=>({follower:!!mirroredRoom,signal:!!state.ws,
  sending:mirroredRoom?.view?.hasOutgoingTransfers===true,jobs:state.jobs.length});
// Delay only previously confirmed local-tab cleanup in the isolated native
// test. Other messages and native file transport are untouched.
window.__rtcHoldCleanup=()=>{
  const channel=mirroredRoom.channel, post=channel.postMessage.bind(channel), held=[];
  channel.postMessage=message=>{
    if (message.type==='action' && ['release-download','clear-receive-record'].includes(message.action.kind)) held.push(message);
    else post(message);
  };
  window.__rtcHeldCleanup=()=>held.map(message=>message.action);
  window.__rtcReleaseCleanup=()=>{channel.postMessage=post; held.forEach(message=>post(message));};
};
window.__rtcObserveCleanup=()=>{
  const handle=handleMirroredAction;
  window.__rtcCleanupCount=0;
  handleMirroredAction=(action,tabId)=>{
    handle(action,tabId);
    if (['release-download','clear-receive-record'].includes(action?.kind)) window.__rtcCleanupCount++;
  };
};
window.__rtcReceiptGeneration=name=>state.jobs.find(job=>job.name===name&&job.url)?.receiveGeneration;
window.__rtcHandoffWait=name=>{
  const job=state.jobs.find(j=>j.name===name);
  return {owner:!mirroredRoom, recovering:job?.recovering===true,
    remaining:job?.recovering && Number.isFinite(job.peerRecoveryUntil) ?
      job.peerRecoveryUntil-Date.now() : null, timer:job?.handoffRetryTimer!=null};
};
window.__rtcShieldTakeoverEvidence=()=>({
  owner:!mirroredRoom, resumed:state.lastRoomEntry==='resumed',
  unknown:state.shieldPolicyUncertain,
  blockedCount:[...state.peers.values()].filter(fileExchangeBlocked).length
});
window.__rtcPickerFixture=async()=>{
  const root=await navigator.storage.getDirectory();
  const name='rtc-app-fixture.bin';
  const handle=await root.getFileHandle(name,{create:true});
  window.showSaveFilePicker=async()=>handle;
  renderRoomFiles();
  window.__rtcSaved=async()=>{
    const saved=await handle.getFile();
    const job=state.jobs.find(j=>j.streamSaved);
    return {bytes:saved.size,
      digest:Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',await saved.arrayBuffer())),
        n=>n.toString(16).padStart(2,'0')).join(''),
      saved:!!job?.streamSaved,metrics:job?.streamMetrics||null,url:job?.url||null};
  };
  window.__rtcRemove=()=>root.removeEntry(name);
};
"""

# Test-only hooks on the application ACK handler and source read timing.
# Do not replace WebSocket/RTCDataChannel, selected-pair stats, path approval,
# native heartbeat timing, the file checksum or the download destination.
FAULT_INSTRUMENT = """
const nativeHandleServer = handleServer;
let heldAck = null, fault = null, pinned = null, releaseRead = null;
let verifiedReceipt = null, actualCancelAck = null, retiredChannelCallback = null;
let actualWithdraw = null, heldReadFinished = false;
const originalSendPeer = sendPeer;
sendPeer=(peer,control)=>{
  const sent=originalSendPeer(peer,control);
  if(sent && control.kind==='file-canceled') actualCancelAck=JSON.stringify(control);
  if(sent && control.kind==='file-withdraw') actualWithdraw=JSON.stringify(control);
  return sent;
};
window.__rtcActualCancelAck=()=>actualCancelAck;
window.__rtcActualWithdraw=()=>actualWithdraw;
window.__rtcHeldReadFinished=()=>heldReadFinished;
// Controlled local readiness latch only: preserve the actual native channel,
// signaling socket and stats; production restore must freshly attest the path.
let idleCatalogPin=null, idleCatalogWithdrawReceived=0;
const originalCatalogReceive=receiveChannel;
receiveChannel=(peer,data)=>{
  if (peer===idleCatalogPin?.peer && typeof data==='string' && !peer.ready) {
    try { if (JSON.parse(data).kind==='file-withdraw') idleCatalogWithdrawReceived++; }
    catch { /* production validates the envelope */ }
  }
  return originalCatalogReceive(peer,data);
};
window.__rtcIdleCatalogPin=()=>{
  const peer=[...state.peers.values()][0];
  if (!peer?.ready || !peer.verified || !peer.remoteReady ||
      !(peer.channel instanceof RTCDataChannel) || peer.channel.readyState!=='open' ||
      state.active || state.queue.length || peer.sending.size)
    throw Error('idle catalog fixture requires an idle verified native link');
  idleCatalogPin={peer,channel:peer.channel,ws:state.ws};
  idleCatalogWithdrawReceived=0;
};
window.__rtcIdleCatalogHold=()=>{
  const peer=idleCatalogPin?.peer;
  if (!peer?.ready || state.peers.get(peer.id)!==peer || peer.channel!==idleCatalogPin.channel)
    throw Error('idle catalog fixture lost its verified channel');
  peer.ready=false;
  suspendReceivesForSignalRecovery(peer);
  renderPeers();
};
window.__rtcIdleCatalogRestore=async()=>{
  const peer=idleCatalogPin?.peer;
  if (state.peers.get(peer?.id)!==peer || peer.channel!==idleCatalogPin.channel)
    throw Error('idle catalog fixture must restore the original channel');
  await restorePeerAfterTransientDisconnect(peer);
};
window.__rtcIdleCatalogEvidence=()=>{
  const peer=idleCatalogPin?.peer;
  return {sameSocket:idleCatalogPin?.ws===state.ws, samePeer:state.peers.get(peer?.id)===peer,
    sameChannel:idleCatalogPin?.channel===peer?.channel, native:peer?.channel instanceof RTCDataChannel,
    ready:!!peer?.ready, verified:!!peer?.verified, remoteReady:!!peer?.remoteReady,
    route:peer?.routeInfo?.code, receivedWhileUnready:idleCatalogWithdrawReceived,
    names:[...state.offers.values()].filter(o=>o.peerId===peer?.id).flatMap(o=>o.files.map(f=>f.name)),
    jobs:state.jobs.length, idle:!state.active && !state.queue.length && !peer?.sending?.size};
};
window.__rtcSending=()=>[...state.peers.values()].flatMap(peer=>[...peer.sending.values()]
  .map(token=>({cancelled:token.cancelled,native:token.channel instanceof RTCDataChannel})));
window.__rtcCaptureChannelCallback=()=>{
  const peer=[...state.peers.values()][0];
  if(!peer?.ready || !peer.verified || !peer.remoteReady || !(peer.channel instanceof RTCDataChannel))
    throw Error('no verified native channel for callback observation');
  retiredChannelCallback={channel:peer.channel,callback:peer.channel.onmessage};
  if(typeof retiredChannelCallback.callback!=='function') throw Error('missing channel callback');
};
window.__rtcReplayRetiredCallback=wire=>{
  if(!retiredChannelCallback || [...state.peers.values()].some(p=>p.channel===retiredChannelCallback.channel))
    throw Error('old callback channel is still current');
  retiredChannelCallback.callback({data:wire});
};
window.__rtcSendLateAck=wire=>{
  const peer=[...state.peers.values()][0];
  if(!peer?.ready || !peer.verified || !peer.remoteReady || !(peer.channel instanceof RTCDataChannel))
    throw Error('no verified native channel for duplicate ACK');
  return sendPeer(peer,JSON.parse(wire));
};
window.__rtcCancelAckCount=()=>diagnosticsSnapshot().peers[0].transfer.cancelAcksReceived;
function receiveEvidence() {
  const job = state.active, peer = job && state.peers.get(job.peerId);
  const health = diagnosticsSnapshot().signalKeepalive;
  return {
    received:job?.received ?? 0, receiving:job?.status==='传输中',
    sameSocket:!!pinned && state.ws===pinned.ws,
    samePeer:!!pinned && peer===pinned.peer,
    sameChannel:!!pinned && peer?.channel===pinned.channel,
    sameJob:!!pinned && job===pinned.job,
    native:peer?.channel instanceof RTCDataChannel,
    verified:!!peer?.verified && !!peer?.ready && !!peer?.remoteReady,
    retryPending:health.retryPending, firstMisses:health.firstMisses,
    recovered:health.recoveredAfterMiss, timeouts:health.timeouts,
    disconnects:health.disconnects,
  };
}
window.__rtcArmAckFault=()=>{
  heldAck=null; pinned=null;
  fault={phase:'armed',baseline:diagnosticsSnapshot().signalKeepalive};
};
let sourceConfirmationRateLimited=false;
handleServer=async msg=>{
  if (msg.type==='error' && msg.message==='房间操作过于频繁') sourceConfirmationRateLimited=true;
  if (msg.type==='keepalive-ack' && fault?.phase==='armed' &&
      msg.seq===signalKeepalivePending && signalKeepaliveRetry===null) {
    heldAck=msg.seq;
    fault.phase='held';
    return; // simulate one missing application ACK, not native WS closure
  }
  if (msg.type==='keepalive-ack' && fault?.phase==='held' &&
      signalKeepaliveRetry?.seq===heldAck && msg.seq===signalKeepalivePending) {
    fault.before=receiveEvidence();
    await nativeHandleServer(msg);
    fault.after=receiveEvidence();
    fault.phase='recovered';
    return;
  }
  return nativeHandleServer(msg);
};
window.__rtcFault=()=>fault;
window.__rtcSignalHealth=()=>({
  ...diagnosticsSnapshot().signalKeepalive,
  pendingAgeMs:signalKeepaliveSentMono===null?null:Math.round(performance.now()-signalKeepaliveSentMono),
  recheckScheduled:signalKeepaliveRecheckTimer!==null
});
window.__rtcReceiveEvidence=receiveEvidence;
window.__rtcReceiveParts=()=>({
  segments:state.active.chunks.filter(c=>c instanceof Blob).length,
  frames:state.active.chunks.filter(c=>c instanceof ArrayBuffer).length
});
window.__rtcPinReceive=()=>{
  const job=state.active, peer=state.peers.get(job?.peerId);
  if (!job || !peer || !peer.ready) throw Error('no verified active receive');
  pinned={job,peer,channel:peer.channel,ws:state.ws};
  return receiveEvidence();
};
// Hold one batch after a real, aligned RTC prefix. No fabricated progress.
window.__rtcGateSource=(name, offset=ORDINARY_READ_BATCH_BYTES)=>{
  const source=[...state.outbound.values()].flatMap(files=>[...files.values()])
    .find(file=>file.name===name);
  if (!source || source.size<=offset || offset%ORDINARY_READ_BATCH_BYTES) throw Error('invalid test offset');
  const slice=source.slice.bind(source);
  let gated=false;
  source.slice=(...args)=>{
    const part=slice(...args);
    if (!gated && args[0]===offset) {
      gated=true;
      const read=part.arrayBuffer.bind(part);
      part.arrayBuffer=async()=>{
        heldReadFinished=false;
        await new Promise(resolve=>{releaseRead=resolve;});
        try { return await read(); } finally { heldReadFinished=true; }
      };
    }
    return part;
  };
};
window.__rtcSourceHeld=()=>releaseRead!==null;
window.__rtcReleaseSource=()=>{
  const release=releaseRead;
  if (!release) throw Error('source not held');
  releaseRead=null;
  release();
};
window.__rtcCloseSignal=()=>state.ws.close();
// A controlled local session-loss test: only this sender's own membership
// is forgotten. The real local service allocates a fresh member normally;
// browser-owned File handles, production catalog and RTC stay unmodified.
let priorLocalMembership=null;
window.__rtcLoseOwnSession=()=>{
  priorLocalMembership=state.id;
  sourceConfirmationRateLimited=false;
  state.token='';
  forgetRoom();
  state.ws.close();
};
window.__rtcNewLocalMembership=()=>!!priorLocalMembership && !!state.id &&
  state.id!==priorLocalMembership && state.lastRoomEntry==='joined' &&
  state.ws?.readyState===WebSocket.OPEN;
window.__rtcOwnSessionProgress=()=>({
  signal:state.ws?.readyState===WebSocket.OPEN,
  entry:state.lastRoomEntry,
  changed:!!priorLocalMembership && !!state.id && state.id!==priorLocalMembership,
  rateLimited:sourceConfirmationRateLimited,signalErrors:state.signalErrors
});
window.__rtcOriginalReceiveRetained=()=>!!pinned && state.jobs.includes(pinned.job) &&
  pinned.job.peerId===pinned.peer.id && !pinned.job.recovering &&
  !pinned.job.url && pinned.job.received===0 && !pinned.job.chunks.length;
window.__rtcDrainSnapshot=()=>diagnosticsSnapshot().peers[0].transfer;
window.__rtcClosedTransfers=()=>diagnosticsSnapshot().closedTransferHistory;
// Observe only these synthetic fixtures from within the app module scope.
window.__rtcBatchOutcomes=names=>names.map(name=>receiveJobOutcome(state.jobs.find(j=>j.name===name)));
window.__rtcBatchReport=()=>diagnosticsSnapshot().receive;
window.__rtcRememberReceipt=name=>{
  const job=state.jobs.find(j=>j.name===name);
  if (!job?.url || job.received!==job.size) throw Error('no verified receipt to retain');
  verifiedReceipt={job,url:job.url};
};
window.__rtcReceiptRetained=()=>!!verifiedReceipt && state.jobs.includes(verifiedReceipt.job) &&
  verifiedReceipt.job.url===verifiedReceipt.url && verifiedReceipt.job.received===verifiedReceipt.job.size;
window.__rtcObserveBatch=names=>{
  const original=startSendingFile, requests=[], fixtureIds=new Map();
  startSendingFile=(peer, request)=>{
    const file=state.outbound.get(request.offerId)?.get(request.fileId);
    const key=JSON.stringify([request.offerId,request.fileId]);
    const index=names.indexOf(file?.name);
    if(index>=0) fixtureIds.set(key,index);
    // Count a request for an already withdrawn fixture too.
    if(fixtureIds.has(key)) requests.push([fixtureIds.get(key)+1,request.offset ?? 0]);
    return original(peer,request);
  };
  window.__rtcBatchRequests=()=>requests.slice();
  window.__rtcEndBatch=()=>{
    startSendingFile=original;
    return requests;
  };
};
window.__rtcStallWaiting=()=>{
  const peer=pinned?.peer,job=pinned?.job;
  return !!job?.recovering && job.stallRecoveryCount===1 &&
    job.lastStallOrigin==='receiver' && state.ws===pinned.ws &&
    state.peers.get(job.peerId)===peer && peer.channel===pinned.channel &&
    !!peer.ready && !!peer.receiveDrain?.nonce && job.received===256*1024;
};
window.__rtcOldSendCancelled=()=>[...state.peers.values()].some(peer=>
  !!peer.sendDrainNonce && [...peer.sending.values()].some(token=>token.cancelled));
window.__rtcStallResult=name=>{
  const job=state.jobs.find(j=>j.name===name);
  const peer=job && state.peers.get(job.peerId);
  return {sameJob:job===pinned?.job,sameSocket:state.ws===pinned?.ws,
    samePeer:peer===pinned?.peer,sameChannel:peer?.channel===pinned?.channel,
    verified:!!peer?.ready && !!peer.verified && !!peer.remoteReady,
    native:peer?.channel instanceof RTCDataChannel,
    saved:!!job?.url,resumedBytes:job?.resumedBytes||0,resumeCount:job?.resumeCount||0,
    stallRecoveries:job?.stallRecoveryCount||0,lastStallOrigin:job?.lastStallOrigin||null,
    disconnects:diagnosticsSnapshot().signalKeepalive.disconnects};
};
window.__rtcQueueEvidence=names=>{
  const jobs=state.jobs.filter(j=>names.includes(j.name));
  return {total:jobs.length,unique:new Set(jobs.map(j=>j.name)).size,
    verified:jobs.filter(j=>!!j.url && j.received===j.size).length,
    remaining:state.queue.filter(j=>names.includes(j.name)).length,
    active:names.includes(state.active?.name),disconnects:diagnosticsSnapshot().signalKeepalive.disconnects};
};
window.__rtcResumeEvidence=name=>{
  const job=state.jobs.find(j=>j.name===name);
  const peer=job && state.peers.get(job.peerId);
  return {
    sameJob:!!pinned && job===pinned.job,
    newSocket:!!pinned && !!state.ws && state.ws!==pinned.ws,
    newPeer:!!pinned && !!peer && peer!==pinned.peer,
    newChannel:!!pinned && !!peer?.channel && peer.channel!==pinned.channel,
    native:peer?.channel instanceof RTCDataChannel,
    verified:!!peer?.ready && !!peer?.verified && !!peer?.remoteReady,
    resumedBytes:job?.resumedBytes||0,resumeCount:job?.resumeCount||0,
    saved:!!job?.url,disconnects:diagnosticsSnapshot().signalKeepalive.disconnects
  };
};
"""


# Affect only the old sender's existing native, previously verified selected
# candidate pair. Downgrade its observed state; never supply an approval,
# substitute an address/type, or modify stats on the replacement connection.
MIDPATH_INSTRUMENT = """
let oldMidPathPeer=null, midPathSamples=0, otherMidPathSamples=0, lastMidPathAlternative=null;
const selectedMidPath=(stats)=>{
  const transport=[...stats.values()].find(s=>s.type==='transport' && s.selectedCandidatePairId);
  const pair=transport ? stats.get(transport.selectedCandidatePairId)
    : [...stats.values()].find(s=>s.type==='candidate-pair' && s.selected===true && s.state==='succeeded');
  return {pair, selectedBy:transport ? 'transport' : pair ? 'pair-flag' : 'none'};
};
const candidateShape=(stats)=>{
  const {pair,selectedBy}=selectedMidPath(stats);
  const type=id=>{
    const value=stats.get(id)?.candidateType;
    return ['host','prflx','srflx','relay'].includes(value) ? value : 'unavailable';
  };
  return {selectedBy,
    pairState:['frozen','waiting','in-progress','failed','succeeded'].includes(pair?.state)
      ? pair.state : 'unavailable',
    nominated:pair?.nominated===true ? 'yes' : pair?.nominated===false ? 'no' : 'missing',
    localType:type(pair?.localCandidateId), remoteType:type(pair?.remoteCandidateId)};
};
async function midPathSnapshot(peer, stats) {
  if (!peer) return {eligible:false, reason:'no-peer'};
  const snapshot={attempt:peer.attempt, cachedRoute:peer.routeInfo?.code||'unavailable',
    ready:!!peer.ready, remoteReady:!!peer.remoteReady, provenHostPair:!!peer.remoteHostPairVerified,
    channel:peer.channel?.readyState||'none'};
  let verdict;
  try {
    stats ??= await peer.pc.getStats();
    // A read-only copy of one native report for comparison; the app's
    // normal path approvals still use its own native peer and checks.
    verdict=await inspectSelectedPath({
      getStats:async()=>stats, connectionState:peer.pc.connectionState, iceConnectionState:peer.pc.iceConnectionState
    },{remoteReady:peer.remoteReady,remoteHostPairVerified:peer.remoteHostPairVerified,
       channelOpen:peer.channel?.readyState==='open'});
  } catch { return {...snapshot,eligible:false,reason:'stats-error'}; }
  const shape=candidateShape(stats);
  return {...snapshot,...shape,pathAllowed:verdict.allowed,activeRoute:verdict.code, localKind:verdict.localAddressKind,
    remoteKind:verdict.remoteAddressKind,
    eligible:peer.ready && peer.attempt>0 && peer.attempt<4 && verdict.allowed &&
      verdict.code==='masked-host-prflx-reciprocal-p2p' &&
      shape.selectedBy==='transport' && shape.nominated==='yes'};
}
window.__rtcCurrentMidPath=()=>midPathSnapshot([...state.peers.values()][0]);
window.__rtcArmMidPath=async()=>{
  const peer=[...state.peers.values()][0];
  const original=peer.pc.getStats.bind(peer.pc);
  const snapshot=await midPathSnapshot(peer);
  if (!snapshot.eligible) return snapshot;
  oldMidPathPeer=peer;
  peer.pc.getStats=async (...args)=>{
    const stats=await original(...args);
    if (!peer.ready || peer.channel.readyState!=='open') return stats;
    const {pair,selectedBy}=selectedMidPath(stats);
    if (selectedBy!=='transport' || pair?.state!=='succeeded' || pair.nominated!==true ||
        stats.get(pair.localCandidateId)?.candidateType!=='host' ||
        stats.get(pair.remoteCandidateId)?.candidateType!=='prflx') {
      otherMidPathSamples=Math.min(255,otherMidPathSamples+1);
      lastMidPathAlternative=candidateShape(stats);
      return stats;
    }
    midPathSamples=Math.min(255,midPathSamples+1);
    const downgraded=new Map(stats);
    downgraded.set(pair.id,{...pair,state:'in-progress'});
    return downgraded;
  };
  return snapshot;
};
window.__rtcMidPathEvidence=()=>({samples:midPathSamples, otherNativeSamples:otherMidPathSamples,
  lastAlternative:lastMidPathAlternative,lastRouteCheck:oldMidPathPeer?.lastRouteCheckCode||null,
  oldChannel:oldMidPathPeer?.channel?.readyState||'none',
  reconnects:oldMidPathPeer?.transferEvents?.['route-check-reconnect']||0});
"""

# Deterministic fork of the native scenario: test the response to an exhausted
# route check, not the browser's detection/classification of that condition.
# Real normal path checks still run; only one allowed old-send checkpoint
# becomes a negative result. No candidate/stats/socket/channel API is replaced.
MIDPATH_BOUNDARY_INSTRUMENT = """
const nativeTransferPath=requireTransferPath;
let midPathBoundary=null;
requireTransferPath=async (peer,token,phase)=>{
  const allowed=await nativeTransferPath(peer,token,phase);
  const fault=midPathBoundary;
  if (allowed && fault && !fault.fired && fault.peer===peer && fault.token===token &&
      fault.channel===peer.channel && state.peers.get(peer.id)===peer &&
      phase==='传输途中' && token.sentPayload && !token.cancelled) {
    if (fault.hold) {
      await new Promise(resolve=>{fault.release=resolve;});
      fault.release=null;
    }
    fault.fired=true;
    throw new TransferPathCheckError(phase,'prflx-unverified',true);
  }
  return allowed;
};
window.__rtcArmMidPathBoundary=async(hold=false)=>{
  const peer=[...state.peers.values()][0],channel=peer?.channel;
  const tokens=peer ? [...peer.sending.values()] : [];
  const token=tokens[0], snapshot=await midPathSnapshot(peer);
  if (!snapshot.pathAllowed || !peer.verified || !peer.remoteReady || peer.attempt>=4 ||
      !(peer.pc instanceof RTCPeerConnection) || !(channel instanceof RTCDataChannel) ||
      channel.readyState!=='open' || channel.ordered!==true || token?.channel!==channel ||
      tokens.length!==1 || !token.sentPayload || token.stream || token.cancelled)
    throw Error('expected one verified native ordinary send before the injected rejection');
  midPathBoundary={peer,channel,token,ws:state.ws,hold,release:null,fired:false};
  return snapshot;
};
window.__rtcMidPathBoundaryHeld=()=>typeof midPathBoundary?.release==='function';
window.__rtcReleaseMidPathBoundary=()=>midPathBoundary?.release?.();
window.__rtcMidPathRetainedReceive=()=>{
  const job=pinned?.job;
  return {sameSocket:!!pinned && state.ws===pinned.ws,
    sameJob:!!job && state.jobs.includes(job),oldClosed:pinned?.channel?.readyState==='closed',
    recovering:!!job?.recovering,prefix:job?.received??0,saved:!!job?.url};
};
window.__rtcMidPathBoundaryEvidence=()=>{
  const fault=midPathBoundary;
  const replacement=fault && state.peers.get(fault.peer.id);
  return {fired:!!fault?.fired,reconnects:fault?.peer.transferEvents?.['route-check-reconnect']||0,
    sameSocket:state.ws===fault?.ws,newPeer:!!replacement && replacement!==fault.peer,
    newChannel:!!replacement?.channel && replacement.channel!==fault.channel,
    oldClosed:fault?.channel.readyState==='closed',
    native:replacement?.pc instanceof RTCPeerConnection &&
      replacement.channel instanceof RTCDataChannel};
};
"""


# Only the isolated CI browser receives these experimental send-buffer values.
# The public app module, wire frame size, route checks and checksum are unchanged.
BENCH_INSTRUMENT = """
let rtcBenchActive=false,rtcBenchPeak=0,rtcBenchBytes=0,rtcBenchFrames=0;
let rtcBenchWaitCount=0,rtcBenchWaitMs=0,rtcBenchReceiveName=null;
let rtcBenchReceiveJob=null,rtcBenchStarted=null,rtcBenchFinished=null;
window.__rtcBenchArmReceive=name=>{
  rtcBenchReceiveName=name;
  rtcBenchReceiveJob=rtcBenchStarted=rtcBenchFinished=null;
};
window.__rtcBenchReceiveResult=()=>{
  if (!rtcBenchReceiveJob?.url || !Number.isFinite(rtcBenchStarted) ||
      !Number.isFinite(rtcBenchFinished) || rtcBenchFinished<=rtcBenchStarted)
    throw Error('benchmark completion timestamp unavailable');
  const elapsed=rtcBenchFinished-rtcBenchStarted;
  rtcBenchReceiveName=rtcBenchReceiveJob=rtcBenchStarted=rtcBenchFinished=null;
  return elapsed;
};
window.__rtcBenchIdle=()=>{
  const peer=[...state.peers.values()][0];
  return !!peer?.ready && peer.channel instanceof RTCDataChannel &&
    peer.channel.bufferedAmount===0 && peer.sending.size===0;
};
window.__rtcBenchConfigure=([high,low])=>{
  if (!window.__rtcBenchIdle() || ![512,1024,2048].includes(high) || low!==high*0.75)
    throw Error('invalid benchmark configuration or non-idle sender');
  ORDINARY_SEND_BUFFER_MAX=high*1024;
  ORDINARY_SEND_BUFFER_LOW=low*1024;
  [...state.peers.values()][0].channel.bufferedAmountLowThreshold=ORDINARY_SEND_BUFFER_LOW;
  rtcBenchPeak=rtcBenchBytes=rtcBenchFrames=rtcBenchWaitCount=rtcBenchWaitMs=0;
  rtcBenchActive=true;
};
window.__rtcBenchResult=()=>{
  rtcBenchActive=false;
  return {peakBufferedBytes:rtcBenchPeak,bytesSent:rtcBenchBytes,framesSent:rtcBenchFrames,
    bufferWaitCount:rtcBenchWaitCount,bufferWaitMs:Math.round(rtcBenchWaitMs*100)/100};
};
window.__rtcBenchRelease=name=>{
  const job=state.jobs.find(j=>j.name===name);
  if (!job?.url || !settledReceiveRecord(job)) throw Error('benchmark download not verified');
  releaseDownloadCache(job);
};
"""



# The immediately preceding formal release differs in only two application
# hunks. Reconstruct the exact pinned blob from this isolated release fixture;
# verify both Git object hashes BEFORE adding the normal test observers.
# This avoids fetching an external script during a loopback-only RTC run.
CURRENT_APP_BLOB = "fc70e2ee86885f13716e71e06a40dfb56bdfad54"
CACHE_GENERATION_BASE_APP_BLOB = "1f87990b876959aaa55fe0ff83a2f20875b9f45b"
CACHE_GENERATION_REVERT = (
    ("      status: job.status, url: job.url || null, cancelled: job.cancelled,\n      receiveGeneration: job.receiveGeneration,\n", "      status: job.status, url: job.url || null, cancelled: job.cancelled,\n"),
    ("    const receiveGeneration = job.receiveGeneration || crypto.randomUUID();\n    if (job.streamMode) return { ...job, receiveGeneration, url:null, chunks:[], active:false, queued:false,\n", "    if (job.streamMode) return { ...job, url:null, chunks:[], active:false, queued:false,\n"),
    ("    return { ...job, receiveGeneration, blob: blob || null, url, chunks: [], active: false, queued: false,\n", "    return { ...job, blob: blob || null, url, chunks: [], active: false, queued: false,\n"),
    ("    case 'release-download':\n      if (matchesReceiveGeneration(job, action.receiveGeneration)) releaseDownloadCache(job);\n      break;\n    case 'clear-receive-record':\n      if (matchesReceiveGeneration(job, action.receiveGeneration)) clearReceiveRecord(job);\n      break;\n", "    case 'release-download': if (job) releaseDownloadCache(job); break;\n    case 'clear-receive-record': if (job) clearReceiveRecord(job); break;\n"),
    ("  Object.assign(job,{streamMode:true, streamSaved:false, streamSession:s, streamMetrics:null,\n    receiveGeneration:crypto.randomUUID(),\n", "  Object.assign(job,{streamMode:true, streamSaved:false, streamSession:s, streamMetrics:null,\n"),
    ("    name: file.name, size: file.size, received: 0, chunks: [], status: '排队中', url: null, cancelled: false,\n    receiveGeneration: crypto.randomUUID() };\n", "    name: file.name, size: file.size, received: 0, chunks: [], status: '排队中', url: null, cancelled: false };\n"),
    ("// A receipt key is reused by later explicit receives/retries. Bind deferred\n// local-tab cleanup to the exact receive generation, never to its URL or key alone.\nfunction matchesReceiveGeneration(job, generation) {\n  return typeof generation === 'string' && generation.length > 0 && job?.receiveGeneration === generation;\n}\n// Never infer that clicking a browser download link successfully saved it.\nfunction releaseDownloadCache(job) {", "// Never infer that clicking a browser download link successfully saved it.\nfunction releaseDownloadCache(job) {"),
    ("    if (!matchesReceiveGeneration(job, job.receiveGeneration)) return;\n    sendMirrorAction({ kind: 'release-download', peerId: job.peerId,\n      offerId: job.offerId, fileId: job.fileId, receiveGeneration: job.receiveGeneration });", "    sendMirrorAction({ kind: 'release-download', peerId: job.peerId,\n      offerId: job.offerId, fileId: job.fileId });"),
    ("function canClearReceiveCache(job) {\n  if (mirroredRoom && !matchesReceiveGeneration(job, job.receiveGeneration)) return false;\n  return (settledReceiveRecord(job) && !!job.url) || canClearReceiveRecord(job);", "function canClearReceiveCache(job) {\n  return (settledReceiveRecord(job) && !!job.url) || canClearReceiveRecord(job);"),
    ("    .map(job => ({job, key:roomJobKey(job), status:job.status, url:job.url,\n      receiveGeneration:job.receiveGeneration}));", "    .map(job => ({job, key:roomJobKey(job), status:job.status, url:job.url}));"),
    ("    if (!current || current.receiveGeneration !== target.receiveGeneration ||\n        current.url !== target.url || current.status !== target.status ||\n", "    if (!current || current.url !== target.url || current.status !== target.status ||\n"),
    ("    if (!matchesReceiveGeneration(job, job.receiveGeneration)) return;\n    sendMirrorAction({kind:'clear-receive-record', peerId:job.peerId,\n      offerId:job.offerId,fileId:job.fileId,receiveGeneration:job.receiveGeneration});", "    sendMirrorAction({kind:'clear-receive-record', peerId:job.peerId,\n      offerId:job.offerId,fileId:job.fileId});"),
    ("  job.received = 0; job.cancelled = false; job.status = '排队中';\n  job.receiveGeneration = crypto.randomUUID();\n  job.resumedBytes", "  job.received = 0; job.cancelled = false; job.status = '排队中';\n  job.resumedBytes"),
)
HANDOFF_DEADLINE_BASE_APP_BLOB = "d16e72cde19c958cffccc8d2d4ab014a575cdfad"
HANDOFF_DEADLINE_REVERT = (
    ("      recovering: job.recovering === true,\n      peerRecoveryUntil: job.recovering ? job.peerRecoveryUntil ?? null : null,\n      handoffWait: job.recovering && job.handoffWait === true,\n      peerRecoveryCount: job.peerRecoveryCount || 0,\n", "      recovering: job.recovering === true,\n      peerRecoveryCount: job.peerRecoveryCount || 0,\n"),
    ("  const recoveryLimit = Date.now() + PEER_RECEIVE_RECOVERY_MS;\n  state.jobs = view.jobs.map(job => {\n    // An authorized handle", "  state.jobs = view.jobs.map(job => {\n    // An authorized handle"),
    ("    const missingSavedFile = !url && Boolean(job.url);\n    // Keep the original wait across owners. Older snapshots and fresh\n    // handoff interruptions get at most one new bounded recovery window.\n    const inheritedWait = job.recovering && Number.isFinite(job.peerRecoveryUntil);\n    return { ...job, blob: blob || null, url, chunks: [], active: false, queued: false,\n      recovering: Boolean(recovering),\n      peerRecoveryUntil: recovering ? Math.min(inheritedWait ? job.peerRecoveryUntil : recoveryLimit, recoveryLimit) : null,\n      handoffWait: Boolean(recovering && (inheritedWait ? job.handoffWait : !job.peerRecoveryCount)),", "    const missingSavedFile = !url && Boolean(job.url);\n    return { ...job, blob: blob || null, url, chunks: [], active: false, queued: false,\n      recovering: Boolean(recovering),"),
    ("  state.queue = [];\n  state.active = null;\n  state.leaving = false;\n  for (const job of state.jobs) {\n    if (!job.recovering) continue;\n    if (Date.now() >= job.peerRecoveryUntil) expirePeerRecovery(job);\n    else armPeerRecoveryWait(job);\n  }\n  try { sessionStorage.removeItem('lan-room-mirror-code'); }", "  state.queue = [];\n  state.active = null;\n  state.leaving = false;\n  try { sessionStorage.removeItem('lan-room-mirror-code'); }"),
    ("function expirePeerRecovery(job) {\n  clearTimeout(job.handoffRetryTimer);\n  job.handoffRetryTimer = null;\n  job.recovering = false;\n  job.handoffWait = false;", "function expirePeerRecovery(job) {\n  clearTimeout(job.handoffRetryTimer);\n  job.handoffRetryTimer = null;\n  job.recovering = false;"),
    ("    job.verification = null;\n    job.handoffWait = false;\n    const retain = canRetainReceivePrefix(job);", "    job.verification = null;\n    const retain = canRetainReceivePrefix(job);"),
    ("    job.fromHandoff = (job.handoffWait || job.peerRecoveryUntil == null) && !job.peerRecoveryCount;\n    job.handoffWait = false;\n    job.peerRecoveryUntil = null;", "    job.fromHandoff = job.peerRecoveryUntil == null && !job.peerRecoveryCount;\n    job.peerRecoveryUntil = null;"),
)
EXIT_CONFIRMATION_BASE_APP_BLOB = "35c69590965d64816c2181eb64472b21fd3b32a9"
EXIT_CONFIRMATION_REVERT = (
    ('  "完整调试报告含配对凭据、网络地址及文件名。请勿公开分享。确定复制或下载？": "The full debug report includes pairing credentials, network addresses and file names. Do not share publicly. Copy or download it?",\n', '  "当前有文件正在传输，退出将中断此任务。确定退出？": "A file is being transferred. Exiting will interrupt it. Exit anyway?",\n  "完整调试报告含配对凭据、网络地址及文件名。请勿公开分享。确定复制或下载？": "The full debug report includes pairing credentials, network addresses and file names. Do not share publicly. Copy or download it?",\n'),
    ('function hasOutgoingTransfers() {\n  return [...state.peers.values()].some(peer => peer.sending?.size);\n}\nfunction roomViewSnapshot() {\n', 'function roomViewSnapshot() {\n'),
    ('    roomEntry: state.lastRoomEntry,\n    hasOutgoingTransfers: hasOutgoingTransfers(),\n    ...(QA_MODE', '    roomEntry: state.lastRoomEntry,\n    ...(QA_MODE'),
    ('  // Send-only tabs may not otherwise render while sending. Publish the\n  // existing owner state to same-profile followers at both boundaries.\n  broadcastRoomView();\n  try {\n    // For large files hash exactly the same chunks that are sent, rather', '  try {\n    // For large files hash exactly the same chunks that are sent, rather'),
    ('    peer.sending.delete(request.fileId);\n    finishSendDrain(peer);\n    broadcastRoomView();\n  }\n}\n', '    peer.sending.delete(request.fileId);\n    finishSendDrain(peer);\n  }\n}\n'),
    ("  let warnedCopies = false, warnedWork = false;\n  for (;;) {\n    if ((mirroredRoom?.code || state.code) !== code || currentRoomExitRevision !== revision) return;\n    // Ordinary Save is only a download request, not confirmation of a\n    // successful write. Mirror handoff can precede its next UI snapshot.\n    const hasCopies = state.jobs.some(job => job.url) || !!mirroredRoom?.savedUrls?.size;\n    const hasWork = Boolean(state.active || state.queue.length ||\n      state.jobs.some(job => job.recovering || job.streamSession) ||\n      (mirroredRoom ? mirroredRoom.view?.hasOutgoingTransfers : hasOutgoingTransfers()));\n    if ((!hasCopies || warnedCopies) && (!hasWork || warnedWork)) break;\n    const warning = [\n      hasWork ? tr('未完成的传输将中断。', 'Unfinished transfers will be interrupted.') : '',\n      hasCopies ? tr('退出将清除接收缓存，请确认所需文件已保存。',\n        'Exiting will clear receive caches. Make sure you have saved the files you need.') : '',\n    ].filter(Boolean).join(homeEnglish ? ' ' : '');\n    if (!await confirmAction(tr('退出配对','Exit pairing'), warning, tr('退出','Exit'))) return;\n    // Let a receive finishing while the dialog was open trigger the\n    // newly applicable cache warning before committing the group exit.\n    warnedCopies ||= hasCopies;\n    warnedWork ||= hasWork;\n  }\n", "  if (state.active && !await confirmAction(tr('退出配对','Exit pairing'),\n      '当前有文件正在传输，退出将中断此任务。确定退出？', tr('退出','Exit'))) return;\n  if ((mirroredRoom?.code || state.code) !== code || currentRoomExitRevision !== revision) return;\n"),
)
CATALOG_APP_BLOB = "23e0a2ad19fa349efc005b7601974e5db9b525cd"
SOURCE_CONFIRM_REVERT = (
    ('  "文件提交或清理结果尚未确认": "File save or cleanup not confirmed",\n  "原配对已结束，请重新选择接收": "Previous connection ended. Select Receive again.",\n  "暂时无法确认是原发送设备。请确认来源后重新接收。": "The original sender could not be verified. Confirm the source and receive again.",\n  "流式接收中断，请检查目标文件并重新选择保存位置": "Streaming receive interrupted. Check the destination and choose a save location again.",\n  "原下载数据不可用": "Previous download data unavailable",\n', '  "文件提交或清理结果尚未确认": "File save or cleanup not confirmed",\n  "原配对已结束，请重新选择接收": "Previous connection ended. Select Receive again.",\n  "流式接收中断，请检查目标文件并重新选择保存位置": "Streaming receive interrupted. Check the destination and choose a save location again.",\n  "原下载数据不可用": "Previous download data unavailable",\n'),
    ("  for (const job of state.jobs) {\n    const trace = receiveRecoveryEvidence.get(job);\n    if (!trace || job.peerId !== offer.peerId ||\n        (!job.recovering && trace.terminal?.reason !== 'recovery-timeout')) continue;\n    if (job.offerId !== offer.offerId) {\n      if (job.peerId === offer.peerId && job.recovering) noteRecoveryBlocked(job, 'different-offer');\n", "  for (const job of state.jobs) {\n    const trace = receiveRecoveryEvidence.get(job);\n    if (!trace || (!job.recovering && trace.terminal?.reason !== 'recovery-timeout')) continue;\n    if (job.offerId !== offer.offerId) {\n      if (job.peerId === offer.peerId && job.recovering) noteRecoveryBlocked(job, 'different-offer');\n"),
    ('  const peer = state.peers.get(offer.peerId);\n  if (!peerTransferReady(peer) || peer.receiveDrain) return;\n  let restored = 0, expired = 0, sourceChanged = 0;\n  for (const job of state.jobs) {\n    if (!job.recovering || job.cancelled || job.url ||\n', '  const peer = state.peers.get(offer.peerId);\n  if (!peerTransferReady(peer) || peer.receiveDrain) return;\n  let restored = 0, expired = 0;\n  for (const job of state.jobs) {\n    if (!job.recovering || job.cancelled || job.url ||\n'),
    ("      continue;\n    }\n    // A different member session requires a new explicit receive decision,\n    // even when a surviving sender page still has its original File handles.\n    // Do not rebind the old receipt or carry its prefix onto a new source.\n    if (job.peerId !== offer.peerId) {\n      clearTimeout(job.handoffRetryTimer);\n      job.handoffRetryTimer = null;\n      job.recovering = false;\n      job.peerRecoveryUntil = null;\n      discardReceivePrefix(job);\n      job.received = 0;\n      job.status = '失败：暂时无法确认是原发送设备。请确认来源后重新接收。';\n      const old = originalRetryFile(job);\n      if (old) old.status = 'failed';\n      noteRecoveryTerminal(job);\n      sourceChanged += 1;\n      continue;\n    }\n    // A foregrounded browser can dispatch catalog replay before a delayed\n    // recovery timer. Do not auto-request after the original wait expired.\n", '      continue;\n    }\n    job.peerId = offer.peerId;\n    // A foregrounded browser can dispatch catalog replay before a delayed\n    // recovery timer. Do not auto-request after the original wait expired.\n'),
    ('    renderRoomFiles();\n    startNext();\n  } else if (expired || sourceChanged) renderRoomFiles();\n}\nfunction acceptFile(offer, file) {\n', '    renderRoomFiles();\n    startNext();\n  } else if (expired) renderRoomFiles();\n}\nfunction acceptFile(offer, file) {\n'),
    ("    '失败：连接中断，请重新选择保存位置'].includes(status)) return 'transport-interrupted';\n  if (status === '失败：原配对已结束，请重新选择接收') return 'pairing-ended';\n  if (status === '失败：暂时无法确认是原发送设备。请确认来源后重新接收。') return 'source-unconfirmed';\n  if (status === '失败：连接恢复超时，请手动重试') return 'recovery-timeout';\n  if (status === '失败：已接收数据与原文件不一致，请手动重试') return 'resume-prefix-mismatch';\n", "    '失败：连接中断，请重新选择保存位置'].includes(status)) return 'transport-interrupted';\n  if (status === '失败：原配对已结束，请重新选择接收') return 'pairing-ended';\n  if (status === '失败：连接恢复超时，请手动重试') return 'recovery-timeout';\n  if (status === '失败：已接收数据与原文件不一致，请手动重试') return 'resume-prefix-mismatch';\n"),
    ("      const status = job.url ? '可保存' : job.streamSaved ? '已保存' : job.status;\n      const size = showProgress ? `${humanSize(job.received)} / ${humanSize(job.size)}` : humanSize(job.size);\n      const sourceUnconfirmed = job.status === '失败：暂时无法确认是原发送设备。请确认来源后重新接收。';\n      let statusText = uiText(sourceUnconfirmed ? status.slice(3) : status);\n      if (ordinaryFailed && !sourceUnconfirmed && !job.url && !retryAvailable) {\n        if (retryGate === 'offline') statusText = tr('发送设备已离线，重新连接后可再次接收',\n          'Sending device offline. Reconnect to receive again.');\n", "      const status = job.url ? '可保存' : job.streamSaved ? '已保存' : job.status;\n      const size = showProgress ? `${humanSize(job.received)} / ${humanSize(job.size)}` : humanSize(job.size);\n      let statusText = uiText(status);\n      if (ordinaryFailed && !job.url && !retryAvailable) {\n        if (retryGate === 'offline') statusText = tr('发送设备已离线，重新连接后可再次接收',\n          'Sending device offline. Reconnect to receive again.');\n"),
)
UI_CANDIDATE_APP_BLOB = "23d6e65f1e9365d43eced69bcad6adfd7f572ae5"
CATALOG_CANDIDATE_REVERT = (
    ("  releaseRoomTab(false);\n  for (const peer of state.peers.values()) {\n    peer.pendingWithdrawals = [];\n    peer.disclosedOffers?.clear();\n    clearTimeout(peer.connectTimer);", "  releaseRoomTab(false);\n  for (const peer of state.peers.values()) {\n    clearTimeout(peer.connectTimer);"),
    ("  rememberClosedTransfer(peer, 'peer-removed');\n  peer.pendingWithdrawals = [];\n  peer.disclosedOffers?.clear();\n  if (qaArmed?.peerId === id) qaCancelPlan();", "  rememberClosedTransfer(peer, 'peer-removed');\n  if (qaArmed?.peerId === id) qaCancelPlan();"),
    ("      rememberClosedTransfer(peer, 'signal-lost');\n      peer.pendingWithdrawals = [];\n      peer.disclosedOffers?.clear();\n      clearTimeout(peer.connectTimer);", "      rememberClosedTransfer(peer, 'signal-lost');\n      clearTimeout(peer.connectTimer);"),
    ("      beginReceiveDrain(peer);", "      // There may be no queued receives yet; prevent new accepts against a\n      // stale catalogue while awaiting the same ordered barrier.\n      for (const [key, current] of state.offers) {\n        if (current.peerId === peerId) state.offers.delete(key);\n      }\n      beginReceiveDrain(peer);"),
    ("    if (peer.disclosedOffers?.has(offerId)) {\n      // Never send identifiers from an undisclosed offer, including while\n      // shielded. Each withdrawn file contributes at most one pending notice.\n      (peer.pendingWithdrawals ??= []).push({ kind: 'file-withdraw', offerId, fileId });\n      if (!offer.files.length) {\n        peer.disclosedOffers.delete(offerId);\n        peer.syncedOffers.delete(offerId);\n      }\n      flushPendingWithdrawals(peer);\n    }", "    const control = { kind: 'file-withdraw', offerId, fileId };\n    if (peerShielded(peer) && peer.syncedOffers.has(offerId)) (peer.shieldedWithdrawals ??= []).push(control);\n    else sendPeer(peer, control);"),
    ("      peer.syncedOffers.add(offer.offerId);\n      // The offer can only shrink; remember exposure across replay resets.\n      (peer.disclosedOffers ??= new Set()).add(offer.offerId);\n    }\n  }\n}\nfunction shareFiles", "      peer.syncedOffers.add(offer.offerId);\n    }\n  }\n}\nfunction shareFiles"),
    ("// A paused/blocked link may miss withdrawals. Retry only when existing\n// readiness/sync events run, in order, before publishing any current catalog.\nfunction flushPendingWithdrawals(peer) {\n  if (!peerTransferReady(peer) || state.peers.get(peer.id) !== peer) return false;\n  const pending = peer.pendingWithdrawals;\n  for (let sent = 0; sent < (pending?.length || 0); sent += 1) {\n    if (!sendPeer(peer, pending[sent])) {\n      pending.splice(0, sent);\n      return false;\n    }\n  }\n  if (pending) pending.length = 0;\n  return true;\n}\n// File objects remain in the uploader's browser; the signalling server stores none.\n// Each verified peer gets the current room file catalog, including later joiners.\nfunction syncSharedOffers(peer) {\n  if (!flushPendingWithdrawals(peer)) return;", "// File objects remain in the uploader's browser; the signalling server stores none.\n// Each verified peer gets the current room file catalog, including later joiners.\nfunction syncSharedOffers(peer) {\n  if (!peerTransferReady(peer)) return;"),
    ("  if (onlyPeer) {\n    // Catalog controls can be lost during a readiness lapse even with no\n    // receive jobs. Keep verified downloads/jobs, but require a fresh list.\n    let invalidated = false;\n    for (const [key, offer] of state.offers) {\n      if (offer.peerId === onlyPeer.id) {\n        state.offers.delete(key);\n        invalidated = true;\n      }\n    }\n    if (affected || (invalidated && !closing)) renderRoomFiles();\n    if (affected) queueMicrotask(startNext);\n  }", "  if (onlyPeer && affected) {\n    for (const [key, offer] of state.offers) {\n      if (offer.peerId === onlyPeer.id) state.offers.delete(key);\n    }\n    renderRoomFiles();\n    queueMicrotask(startNext);\n  }"),
    ("  // syncSharedOffers replays pending disclosed withdrawals before the catalog.\n  peer.syncedOffers.clear();", "  // Only previously disclosed withdrawals, after restoring exchange.\n  for (const control of peer.shieldedWithdrawals || []) sendPeer(peer, control);\n  peer.shieldedWithdrawals = [];\n  peer.syncedOffers.clear();"),
)
FORMAL_APP_BLOB = "6f5c98dd213c71a3a79a634e1cd210a5b0415e7a"
# This UI-only candidate is pinned separately. Restore exact formal 7afec588
# first, then retain the previous withdrawal-fix compatibility regression.
UI_CANDIDATE_REVERT = (
    ("""  "在其他设备打开同一网站地址，输入相同配对码。": "Open the same website on another device and enter the same pairing code.",""", """  "请在其他设备输入相同配对码": "Enter the same pairing code on another device.","""),
    ("""      ? uiText('在其他设备打开同一网站地址，输入相同配对码。')""", """      ? uiText('请在其他设备输入相同配对码')"""),
    ("""let toastTimer = null;
let receiveFocusRevealFrame = null;
// A room notice temporarily makes the header sticky. Keep keyboard-focused
// file actions visible without changing the notice, focus, or pointer scroll.
function queueReceiveFocusReveal() {
  if ($('room-screen').hidden || $('toast').hidden ||
      receiveFocusRevealFrame !== null || typeof window.requestAnimationFrame !== 'function') return;
  receiveFocusRevealFrame = window.requestAnimationFrame(() => {
    receiveFocusRevealFrame = null;
    if ($('room-screen').hidden || $('toast').hidden) return;
    const root = $('incoming-requests'), action = document.activeElement;
    if (!action || !root.contains(action) || !receiveActionKeys.has(action) ||
        action.disabled || !action.matches(':focus-visible')) return;
    const header = $('room-toast-slot').closest('.site-header');
    if (!header || getComputedStyle(header).position !== 'sticky') return;
    const cover = header.getBoundingClientRect(), rect = action.getBoundingClientRect();
    if (!rect.width || !rect.height || rect.right <= cover.left || rect.left >= cover.right) return;
    // On desktop the file list can clip its own contents. Do not move the
    // document for a region the header isn't actually covering.
    const rootBox = root.getBoundingClientRect();
    const listClips = /^(auto|scroll|hidden|clip)$/.test(getComputedStyle(root).overflowY);
    const top = Math.max(0, rect.top, listClips ? rootBox.top : 0);
    const bottom = Math.min(window.innerHeight, rect.bottom, listClips ? rootBox.bottom : window.innerHeight);
    if (bottom <= top || bottom <= cover.top || top >= cover.bottom ||
        cover.bottom >= window.innerHeight) return;
    // Use the smallest document scroll that clears the sticky header, with
    // a small outline gap only when the whole control fits below it.
    const gap = Math.min(6, Math.max(0, window.innerHeight - cover.bottom - rect.height));
    const delta = Math.max(-window.scrollY, Math.floor(rect.top - cover.bottom - gap));
    if (delta < 0) window.scrollBy(0, delta);
  });
}
function showToast(message, tone = 'success', visualOnly = false) {""", """let toastTimer = null;
function showToast(message, tone = 'success', visualOnly = false) {"""),
    ("""  $('toast-message').textContent = uiText(lastToastText);
  toast.hidden = false;
  queueReceiveFocusReveal();
  toastTimer = setTimeout(() => {""", """  $('toast-message').textContent = uiText(lastToastText);
  toast.hidden = false;
  toastTimer = setTimeout(() => {"""),
    ("""const receiveActionKeys = new WeakMap();
$('incoming-requests').addEventListener('focusin', queueReceiveFocusReveal);
function replaceReceiveRows(root, rows, focused, next) {""", """const receiveActionKeys = new WeakMap();
function replaceReceiveRows(root, rows, focused, next) {"""),
    ("""      const button = elem('button', 'secondary small-button', uiText('接收'));
      button.type = 'button';
      // replaceReceiveRows keeps the live focused node and replaces onclick
      // with the current offer/file handler after an unrelated catalog update.
      button.onclick = () => acceptFile(offer, file);
      button.disabled = mirrorActionsUnavailable() || !peerTransferReady(state.peers.get(offer.peerId));
      trackReceiveAction(button, {peerId:offer.peerId,offerId:offer.offerId,fileId:file.id}, 'receive');
      actions.append(button);""", """      const button = addButton(actions, '接收', () => acceptFile(offer, file));
      button.disabled = mirrorActionsUnavailable() || !peerTransferReady(state.peers.get(offer.peerId));"""),
)
PREVIOUS_APP_BLOB = "ace88b831fafaeaf9cc735babfcb6681d4b0fd23"
PREVIOUS_APP_RELEASE = "41372c3ed84e49ded1925164d20415f815ae429b"
PREVIOUS_APP_REVERT = (
    ("""      const stalledRecovery = stalled?.recovering && !stalled.cancelled &&
        state.jobs.includes(stalled) && stalled.peerId === peer.id &&
        Date.now() < stalled.peerRecoveryUntil;
      // An active ordinary withdrawal also leaves a raw send boundary
      // unresolved, even when the withdrawn receive is already terminal.
      // Replacing the channel restores a fresh catalogue for future receives.
      if ((stalledRecovery || drain.withdrawal) && !peer.sending.size &&
""", """      if (stalled?.recovering && !stalled.cancelled &&
          state.jobs.includes(stalled) && stalled.peerId === peer.id &&
          Date.now() < stalled.peerRecoveryUntil && !peer.sending.size &&
"""),
    ("""  if (state.active?.peerId === peerId && state.active?.offerId === offerId &&
      state.active?.fileId === fileId) {
    const active = state.active, peer = state.peers.get(peerId);
    // The sender withdraws its catalogue entry immediately, but its old
    // ordinary source read may still be unwinding. A file-withdraw is not
    // an ordered send terminal. File-end already received (checking) and
    // framed QA streams have their own safe terminal boundaries.
    const needsDrain = !active.streamMode && !active.streamSession &&
      active.status !== '校验中' && peer?.ready && !peer.receiveDrain;
    finishJob('已撤回');
    if (needsDrain) {
      peer.receiveDrain = {nonce:null, timer:null, tries:0, failed:false, withdrawal:true};
      // Finish the withdrawn job first, then hold only this peer's queued
      // receives before the scheduled startNext microtask can request them.
      // Original recovery deadlines and verified prior saves are preserved.
      suspendReceivesForSignalRecovery(peer);
      // There may be no queued receives yet; prevent new accepts against a
      // stale catalogue while awaiting the same ordered barrier.
      for (const [key, current] of state.offers) {
        if (current.peerId === peerId) state.offers.delete(key);
      }
      beginReceiveDrain(peer);
    }
  }
""", """  if (state.active?.peerId === peerId && state.active?.offerId === offerId &&
      state.active?.fileId === fileId) finishJob('已撤回');
"""),
)


def app_blob_sha(source):
    content = source.encode("utf-8")
    return hashlib.sha1(f"blob {len(content)}\0".encode("ascii") + content).hexdigest()


def previous_release_source(source):
    assert app_blob_sha(source) == CURRENT_APP_BLOB, "mixed-release fixture requires exact current runtime"
    for candidate, previous in CACHE_GENERATION_REVERT:
        assert source.count(candidate) == 1, "cache generation reverse hunk not unique"
        source = source.replace(candidate, previous)
    assert app_blob_sha(source) == CACHE_GENERATION_BASE_APP_BLOB, "cache generation reverse did not restore exact handoff baseline"
    for candidate, previous in HANDOFF_DEADLINE_REVERT:
        assert source.count(candidate) == 1, "handoff deadline reverse hunk not unique"
        source = source.replace(candidate, previous)
    assert app_blob_sha(source) == HANDOFF_DEADLINE_BASE_APP_BLOB, "handoff reverse did not restore exact exit-confirmation baseline"
    for candidate, previous in EXIT_CONFIRMATION_REVERT:
        assert source.count(candidate) == 1, "exit confirmation reverse hunk not unique"
        source = source.replace(candidate, previous)
    assert app_blob_sha(source) == EXIT_CONFIRMATION_BASE_APP_BLOB, "exit reverse did not restore exact source-confirmation baseline"
    for candidate, previous in SOURCE_CONFIRM_REVERT:
        assert source.count(candidate) == 1, "source confirmation reverse hunk not unique"
        source = source.replace(candidate, previous)
    assert app_blob_sha(source) == CATALOG_APP_BLOB, "source confirmation reverse did not restore exact catalog baseline"
    for candidate, previous in CATALOG_CANDIDATE_REVERT:
        assert source.count(candidate) == 1, "catalog candidate reverse hunk not unique"
        source = source.replace(candidate, previous)
    assert app_blob_sha(source) == UI_CANDIDATE_APP_BLOB, "catalog reverse did not restore exact UI baseline"
    for candidate, formal in UI_CANDIDATE_REVERT:
        assert source.count(candidate) == 1, "UI candidate reverse hunk not unique"
        source = source.replace(candidate, formal)
    assert app_blob_sha(source) == FORMAL_APP_BLOB, "UI reverse did not restore exact formal baseline"
    for current, previous in PREVIOUS_APP_REVERT:
        assert source.count(current) == 1, "mixed-release fixture reverse hunk not unique"
        source = source.replace(current, previous)
    assert app_blob_sha(source) == PREVIOUS_APP_BLOB, "mixed-release fixture does not match previous release"
    return source


def inject_observation(route, *, boundary=False, previous_release=False):
    response = route.fetch()
    source = response.body().decode("utf-8")
    if previous_release:
        source = previous_release_source(source)
    source_blob = app_blob_sha(source)

    # Scope the finish observer to the status transition, independent of
    # any diagnostics or UI bookkeeping next to that assignment.
    finish_start = source.index("\nfunction finishJob(status) {\n")
    finish_end = source.index("\nfunction failActive(reason)", finish_start)
    finish = source[finish_start:finish_end]
    status_assignment = "  job.status = status;\n"
    assert finish.count(status_assignment) == 1, "finishJob status assignment changed"
    finish = finish.replace(status_assignment, status_assignment +
        """  if (rtcBenchReceiveJob===job && status==='校验通过，点击保存' && job.url)
    rtcBenchFinished=performance.now();
""")
    source = source[:finish_start] + finish + source[finish_end:]
    # Fail if the production constants or send call changed; never benchmark
    # a silently different controller or substitute a mock RTC data channel.
    substitutions = (
        ("const ORDINARY_SEND_BUFFER_MAX = 512 * 1024;",
         "let ORDINARY_SEND_BUFFER_MAX = 512 * 1024;"),
        ("const ORDINARY_SEND_BUFFER_LOW = 384 * 1024;",
         "let ORDINARY_SEND_BUFFER_LOW = 384 * 1024;"),
        ("  state.jobs.push(job);\n  state.queue.push(job);\n  renderRoomFiles(); startNext();",
         """  state.jobs.push(job);
  state.queue.push(job);
  if (rtcBenchReceiveName===job.name) {
    rtcBenchReceiveJob=job; rtcBenchStarted=performance.now();
  }
  renderRoomFiles(); startNext();"""),
        ("      let bufferWaitDeadline = null;",
         "      let bufferWaitDeadline = null, rtcBenchWaitStart = null;"),
        ("      while (!stream && channel.bufferedAmount + length > ORDINARY_SEND_BUFFER_MAX && !token.cancelled) {",
         """      while (!stream && channel.bufferedAmount + length > ORDINARY_SEND_BUFFER_MAX && !token.cancelled) {
        if (rtcBenchActive && rtcBenchWaitStart===null) rtcBenchWaitStart=performance.now();"""),
        ("      if (chunk.byteLength !== Math.min(CHUNK_SIZE, file.size - offset)) throw new Error('文件数据块大小不匹配');",
         """      if (rtcBenchActive && rtcBenchWaitStart!==null) {
        rtcBenchWaitCount++;
        rtcBenchWaitMs+=performance.now()-rtcBenchWaitStart;
      }
      if (chunk.byteLength !== Math.min(CHUNK_SIZE, file.size - offset)) throw new Error('文件数据块大小不匹配');"""),
        ("        token.sentPayload = true;",
         """        token.sentPayload = true;
        if (rtcBenchActive) {
          rtcBenchPeak=Math.max(rtcBenchPeak,peer.channel.bufferedAmount);
          rtcBenchBytes+=chunk.byteLength;
          rtcBenchFrames+=1;
        }"""),
    )
    for original, replacement in substitutions:
        assert source.count(original) == 1, original
        source = source.replace(original, replacement)
    route.fulfill(response=response, body=source + INSTRUMENT + FAULT_INSTRUMENT + BENCH_INSTRUMENT + MIDPATH_INSTRUMENT +
                  (MIDPATH_BOUNDARY_INSTRUMENT if boundary else "") +
                  f"\nwindow.__rtcFixtureAppBlob={json.dumps(source_blob)};\n")


def stage_gated_receive(a, b, name, payload, extra_files=(), *, offset=256 * 1024):
    a.locator("#send-files").set_input_files([
        {"name": filename, "mimeType": "application/octet-stream", "buffer": data}
        for filename, data in [(name, payload), *extra_files]
    ])
    a.locator("#sent-files").get_by_text(name, exact=True).wait_for(timeout=8000)
    a.evaluate("([name, offset]) => window.__rtcGateSource(name, offset)", [name, offset])
    row = b.locator("#incoming-requests .file-row").filter(has_text=name)
    if extra_files:
        b.locator("#incoming-requests").get_by_role(
            "button", name=f"接收全部 ({1 + len(extra_files)})", exact=True).click(timeout=8000)
    else:
        row.get_by_role("button", name="接收", exact=True).click(timeout=8000)
    timeout = 30000 if offset > 256 * 1024 else 8000
    a.wait_for_function("() => window.__rtcSourceHeld()", timeout=timeout)
    b.wait_for_function("""offset => {
        const e=window.__rtcReceiveEvidence();
        return e.receiving && e.received===offset && e.native && e.verified;
    }""", arg=offset, timeout=timeout)
    return row, b.evaluate("window.__rtcPinReceive()")


def verify_ordinary_download(b, row, name, expected):
    link = row.locator("a.download-link")
    with b.expect_download(timeout=90000) as info:
        link.click(timeout=90000)
    assert info.value.suggested_filename == name
    saved = Path(info.value.path()).read_bytes()
    assert saved == expected
    assert hashlib.sha256(saved).digest() == hashlib.sha256(expected).digest()
    info.value.delete()


def heartbeat_fault_attempt(a, b):
    # Real 20 s watchdog intervals: drop a single received application ACK,
    # keep the native signaling socket open, then let its confirmation ACK
    # settle the existing active transfer. No test-only shortened deadlines.
    b.evaluate("window.__rtcArmAckFault()")
    b.wait_for_function("() => window.__rtcFault().phase==='held'", timeout=30000)
    name = "native-heartbeat-delay.bin"
    payload = b"H" * (1024 * 1024 + 18) + b"!"
    row, pinned = stage_gated_receive(a, b, name, payload)
    try:
        try:
            b.wait_for_function("() => window.__rtcFault().phase==='recovered'", timeout=28000)
        except PlaywrightTimeout:
            print("HEARTBEAT_FAULT_TIMEOUT", json.dumps(b.evaluate("""() => ({
                fault:window.__rtcFault(), receive:window.__rtcReceiveEvidence(),
                health:window.__rtcEvidence(), diagnostics:window.__rtcSignalHealth()
            })"""), ensure_ascii=False))
            raise
        evidence = b.evaluate("window.__rtcFault()")
        baseline, before, after = (evidence[key] for key in ("baseline", "before", "after"))
        assert pinned["received"] == 256 * 1024, pinned
        for point in (before, after):
            assert all(point[k] for k in ("sameSocket", "samePeer", "sameChannel",
                                        "sameJob", "native", "verified", "receiving")), point
            assert point["received"] == pinned["received"], point
            assert point["disconnects"] == baseline["disconnects"], point
            assert point["timeouts"] == baseline["timeouts"], point
            assert point["firstMisses"] == baseline["firstMisses"] + 1, point
        assert before["retryPending"] and not after["retryPending"], evidence
        assert after["recovered"] == baseline["recoveredAfterMiss"] + 1, evidence
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    verify_ordinary_download(b, row, name, payload)
    print("PASS: native RTC transfer retained channel and bytes across a missed heartbeat and verified download",
          json.dumps(evidence, ensure_ascii=False))


def signal_close_attempt(a, b):
    # A real browser WebSocket close is different from one missed heartbeat.
    # The old authorization must be revoked, then an ordinary receive resumes
    # only after the same catalog reappears on a newly verified native channel.
    name = "native-verified-resume.bin"
    offset = 9 * 1024 * 1024 + 256 * 1024
    payload = bytes(range(251)) * 42000 + b"?"
    extra = [(f"native-queued-{i}.bin", bytes([i]) * (32768 * i + 1)) for i in range(1, 5)]
    row, pinned = stage_gated_receive(a, b, name, payload, extra, offset=offset)
    parts = b.evaluate("""() => window.__rtcReceiveParts()""")
    assert parts == {"segments": 9, "frames": 16}, parts
    names = [name, *[filename for filename, _ in extra]]
    assert b.evaluate("names => window.__rtcQueueEvidence(names).remaining", names) == 4
    try:
        b.evaluate("window.__rtcCloseSignal()")
        b.wait_for_function("""() => window.__rtcReceiveEvidence().disconnects >
            """ + str(pinned["disconnects"]), timeout=8000)
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    verify_ordinary_download(b, row, name, payload)
    evidence = b.evaluate("(name) => window.__rtcResumeEvidence(name)", name)
    assert all(evidence[k] for k in ("sameJob", "newSocket", "newPeer", "native",
                                     "verified", "saved")), evidence
    assert evidence["resumedBytes"] == pinned["received"] and evidence["resumeCount"] == 1, evidence
    assert evidence["disconnects"] == pinned["disconnects"] + 1, evidence
    for filename, data in extra:
        queued_row = b.locator("#incoming-requests .file-row").filter(has_text=filename)
        verify_ordinary_download(b, queued_row, filename, data)
    queue_result = b.evaluate("names => window.__rtcQueueEvidence(names)", names)
    assert queue_result == {"total":5,"unique":5,"verified":5,"remaining":0,
                            "active":False,"disconnects":pinned["disconnects"]+1}, queue_result
    print("PASS: actual WebSocket close rebuilt verified RTC and resumed from hash-verified prefix",
          json.dumps(evidence, ensure_ascii=False))
    print("PASS: five-file Receive All queue survived actual socket closure with five verified downloads",
          json.dumps(queue_result, ensure_ascii=False))
    return "passed"


def receive_stall_attempt(a, b):
    # Hold an actual source read after one real 256 KiB batch. The native
    # transport stays connected; let the real 30 s receive watchdog expire.
    name = "native-idle-stall-resume.bin"
    payload = b"T" * (1024 * 1024 + 18) + b"!"
    extra = [("native-idle-stall-queued.txt", b"queued after idle stall")]
    row, pinned = stage_gated_receive(a, b, name, payload, extra)
    try:
        b.wait_for_function("() => window.__rtcStallWaiting()", timeout=45000)
        a.wait_for_function("() => window.__rtcOldSendCancelled()", timeout=8000)
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    verify_ordinary_download(b, row, name, payload)
    evidence = b.evaluate("name => window.__rtcStallResult(name)", name)
    assert all(evidence[k] for k in ("sameJob","sameSocket","samePeer","sameChannel",
                                    "verified","native","saved")), evidence
    assert evidence["resumedBytes"] == pinned["received"] == 256 * 1024, evidence
    assert evidence["resumeCount"] == evidence["stallRecoveries"] == 1, evidence
    assert evidence["lastStallOrigin"] == "receiver", evidence
    assert evidence["disconnects"] == pinned["disconnects"], evidence
    for filename, data in extra:
        queued = b.locator("#incoming-requests .file-row").filter(has_text=filename)
        verify_ordinary_download(b, queued, filename, data)
    print("PASS: ordinary idle watchdog drained a still-connected native RTC send, resumed verified prefix and preserved queued file",
          json.dumps(evidence, ensure_ascii=False), flush=True)


def unanswered_drain_attempt(a, b):
    # Keep a real source read outstanding through all three drain requests.
    # The old sender cannot ACK until the read returns. No peer, path check,
    # timer, ACK or channel is replaced by the test.
    offset = 9 * 1024 * 1024 + 256 * 1024
    fixtures = [("drain-first.bin", bytes(range(253)) * 41000 + b"!")]
    fixtures += [(f"drain-next-{i}.bin", bytes([i]) * size)
                 for i, size in enumerate([65537, 8193, 32768, 1, 0], start=1)]
    names = [name for name, _ in fixtures]
    a.evaluate("names => window.__rtcObserveBatch(names)", names)
    _, pinned = stage_gated_receive(a, b, *fixtures[0], fixtures[1:], offset=offset)
    before = b.evaluate("window.__rtcDrainSnapshot()")
    try:
        a.wait_for_function("() => window.__rtcOldSendCancelled()", timeout=45000)
        b.wait_for_function("() => window.__rtcClosedTransfers().some(t=>t.drainReconnects)",
                            timeout=35000)
        history = b.evaluate("window.__rtcClosedTransfers()")
        closed = next(t for t in reversed(history) if t.get("drainReconnects"))
        assert closed["drainRequestsSent"] - before["drainRequestsSent"] == 3, closed
        assert closed.get("drainAcksReceived", 0) == before["drainAcksReceived"], closed
        assert closed["requestsSent"] == before["requestsSent"], closed
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    for name, data in fixtures:
        row = b.locator("#incoming-requests .file-row").filter(has_text=name)
        verify_ordinary_download(b, row, name, data)
    evidence = b.evaluate("name => window.__rtcStallResult(name)", names[0])
    assert all(evidence[k] for k in ("sameJob","sameSocket","verified","native","saved")), evidence
    assert not evidence["samePeer"] and not evidence["sameChannel"], evidence
    assert evidence["disconnects"] == pinned["disconnects"], evidence
    assert evidence["resumedBytes"] == offset and evidence["resumeCount"] == 1, evidence
    assert evidence["stallRecoveries"] == 1 and evidence["lastStallOrigin"] == "receiver", evidence
    requests = a.evaluate("window.__rtcEndBatch()")
    assert requests == [[1,0],[1,offset],[2,0],[3,0],[4,0],[5,0],[6,0]], requests
    records = b.evaluate("names => window.__rtcBatchOutcomes(names)", names)
    assert [r["connectionRestarts"] for r in records] == [1,0,0,0,0,0], records
    assert all(r["phase"] == "verified" and r["saveReady"] for r in records), records
    print("DRAIN_REPLACEMENT_BATCH", json.dumps({"requests": requests, "downloadsByteAndSha256Verified": 6,
          "drainRequests": 3, "acks": 0, **evidence}), flush=True)
    return "passed"


def interrupted_batch_attempt(a, b):
    # Normal-entry R10 + R11 on one CI host. The first interruption emulates browser offline
    # and closes the signaling socket. The second catches file 2 in flight
    # with file 1 already verified and files 3–6 still waiting.
    prefix = 256 * 1024
    fixtures = [(f"double-break-{i}.bin", bytes([i]) * size) for i, size in
                enumerate([3*prefix+1, 2*prefix+17, 8193, 32768, 1, 0], start=1)]
    names = [name for name, _ in fixtures]
    a.evaluate("names => window.__rtcObserveBatch(names)", names)
    _, pinned = stage_gated_receive(a, b, *fixtures[0], fixtures[1:])
    a.evaluate("name => window.__rtcGateSource(name)", names[1])
    resume_offsets = []
    for index in (0, 1):
        if index:
            a.wait_for_function("() => window.__rtcSourceHeld()", timeout=45000)
            b.wait_for_function("""() => {
              const e=window.__rtcReceiveEvidence();
              return e.receiving && e.received===256*1024 && e.native && e.verified;
            }""", timeout=8000)
            pinned = b.evaluate("window.__rtcPinReceive()")
            # Save the first completed file while the second actual source read is held.
            first = b.locator("#incoming-requests .file-row").filter(has_text=names[0])
            verify_ordinary_download(b, first, names[0], fixtures[0][1])
            b.evaluate("name => window.__rtcRememberReceipt(name)", names[0])
        queue = b.evaluate("names => window.__rtcQueueEvidence(names)", names)
        assert queue["verified"] == index and queue["remaining"] == 5-index, queue
        assert queue["total"] == queue["unique"] == 6, queue
        assert pinned["received"] == prefix and queue["active"] and pinned["native"] and pinned["verified"], (pinned, queue)
        outcomes = b.evaluate("names => window.__rtcBatchOutcomes(names)", names)
        assert all(r["phase"] == "waiting" and not r["saveReady"] and not r["receivedAllBytes"]
                   for r in outcomes[index+1:-1]), outcomes
        try:
            if index == 0:
                b.context.set_offline(True)
                offline = time.monotonic()
            b.evaluate("window.__rtcCloseSignal()")
            b.wait_for_function("count => window.__rtcReceiveEvidence().disconnects > count",
                                arg=pinned["disconnects"], timeout=8000)
            if index == 0:
                time.sleep(max(0, offline + 10 - time.monotonic()))
                assert not b.evaluate("window.__rtcEvidence().signal")
        finally:
            try:
                a.evaluate("window.__rtcReleaseSource()")
            finally:
                if index == 0:
                    b.context.set_offline(False)
        b.wait_for_function("name => window.__rtcResumeEvidence(name).saved",
                            arg=names[index], timeout=45000)
        resume = b.evaluate("name => window.__rtcResumeEvidence(name)", names[index])
        assert all(resume[k] for k in ("sameJob","newSocket","newPeer","newChannel","native","verified")), resume
        assert resume["resumedBytes"] == prefix and resume["resumeCount"] == 1, resume
        assert resume["disconnects"] > pinned["disconnects"], resume
        resume_offsets.append(resume["resumedBytes"])
        if index:
            assert b.evaluate("window.__rtcReceiptRetained()"), "first verified receipt lost after second close"

    # Re-read the retained first receipt and save all other files, including 0 bytes.
    assert b.evaluate("window.__rtcReceiptRetained()")
    for name, data in fixtures:
        row = b.locator("#incoming-requests .file-row").filter(has_text=name)
        verify_ordinary_download(b, row, name, data)
    requests = a.evaluate("window.__rtcEndBatch()")
    assert requests == [[1,0],[1,prefix],[2,0],[2,prefix],[3,0],[4,0],[5,0],[6,0]], requests
    report = b.evaluate("window.__rtcBatchReport()")
    records = report["recent"]
    assert len(records) == report["totalJobs"] == 6 and report["omittedJobs"] == 0, report
    assert all(r["phase"] == "verified" and r["saveReady"] and r["receivedAllBytes"]
               and r["failure"] is None for r in records), records
    for key in ("connectionRestarts", "resumeCount"):
        assert [r[key] for r in records] == [1,1,0,0,0,0], records
    assert [r["resumedBytes"] for r in records] == [prefix,prefix,0,0,0,0], records
    final = b.evaluate("names => window.__rtcQueueEvidence(names)", names)
    assert final["total"] == final["unique"] == final["verified"] == 6, final
    assert final["remaining"] == 0 and not final["active"], final
    print("ORDINARY_DOUBLE_SOCKET_BATCH", json.dumps({"scope":"same-host-native-chromium-normal-entry",
          "requests":requests, "resumeOffsets":resume_offsets, "downloadsByteAndSha256Verified":6,
          "priorVerifiedReceiptRetained":True, "firstSavedBeforeSecondClose":True,
          "disconnects":final["disconnects"], "zeroByteDownloadVerified":True}), flush=True)
    return "passed"


def cancellation_retry_attempt(a, b):
    # A real same-host normal-entry queue: cancel with a real source read held,
    # leave unrelated files queued, reconnect, then explicitly retry from zero.
    prefix = 256 * 1024
    fixtures = [("cancel-prior.bin", b"prior verified"),
                ("cancel-target.bin", b"C" * (3 * prefix + 1)),
                ("cancel-next.bin", b"N" * 32769),
                ("cancel-empty.bin", b"")]
    names = [name for name, _ in fixtures]
    a.evaluate("names => window.__rtcObserveBatch(names)", names)
    a.locator("#send-files").set_input_files([
        {"name": name, "mimeType": "application/octet-stream", "buffer": data}
        for name, data in fixtures])
    def row(name):
        return b.locator("#incoming-requests .file-row").filter(has_text=name)
    row(names[0]).get_by_role("button", name="接收", exact=True).click(timeout=8000)
    verify_ordinary_download(b, row(names[0]), *fixtures[0])
    b.evaluate("name => window.__rtcRememberReceipt(name)", names[0])
    a.evaluate("name => window.__rtcGateSource(name)", names[1])
    b.locator("#incoming-requests").get_by_role("button", name="接收全部 (3)", exact=True).click(timeout=8000)
    a.wait_for_function("() => window.__rtcSourceHeld()", timeout=8000)
    b.wait_for_function("""offset => {
        const e=window.__rtcReceiveEvidence();
        return e.receiving && e.received===offset && e.native && e.verified;
    }""", arg=prefix, timeout=8000)
    try:
        row(names[1]).get_by_role("button", name="取消", exact=True).click()
        a.wait_for_function("() => window.__rtcSending().some(s=>s.native && s.cancelled)", timeout=8000)
        blocked = b.evaluate("names => window.__rtcQueueEvidence(names)", names)
        assert blocked["verified"] == 1 and blocked["remaining"] == 2 and blocked["active"], blocked
        assert row(names[1]).get_by_text("正在取消", exact=False).is_visible()
        assert a.evaluate("window.__rtcBatchRequests()") == [[1,0],[2,0]]
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    for name, data in fixtures[2:]:
        verify_ordinary_download(b, row(name), name, data)
    row(names[1]).get_by_role("button", name="重试", exact=True).wait_for(timeout=8000)
    outcomes = b.evaluate("names => window.__rtcBatchOutcomes(names)", names)
    assert [r["phase"] for r in outcomes] == ["verified","cancelled","verified","verified"], outcomes
    assert not outcomes[1]["saveReady"] and b.evaluate("window.__rtcReceiptRetained()")
    actual_ack = a.evaluate("window.__rtcActualCancelAck()")
    assert actual_ack and json.loads(actual_ack)["kind"] == "file-canceled"
    b.evaluate("window.__rtcCaptureChannelCallback()")
    count = b.evaluate("window.__rtcReceiveEvidence().disconnects")
    b.evaluate("window.__rtcCloseSignal()")
    b.wait_for_function("count => window.__rtcReceiveEvidence().disconnects > count",
                        arg=count, timeout=8000)
    for page in (a,b):
        page.wait_for_function("""() => {
            const e=window.__rtcEvidence(),p=e.peers[0];
            return e.signal && p && p.native && p.verified && p.ready && p.remoteReady;
        }""", timeout=45000)
    retry = row(names[1]).get_by_role("button", name="重试", exact=True)
    retry.wait_for(timeout=8000)
    assert retry.is_enabled(), "manual Retry unavailable after the matching catalog returned"
    assert a.evaluate("window.__rtcBatchRequests()") == [[1,0],[2,0],[3,0],[4,0]]
    a.evaluate("name => window.__rtcGateSource(name)", names[1])
    retry.click()
    a.wait_for_function("() => window.__rtcSourceHeld()", timeout=8000)
    b.wait_for_function("""offset => {
        const e=window.__rtcReceiveEvidence();
        return e.receiving && e.received===offset && e.native && e.verified;
    }""", arg=prefix, timeout=8000)
    try:
        pinned = b.evaluate("window.__rtcPinReceive()")
        before = b.evaluate("window.__rtcCancelAckCount()")
        # A retired callback is a controlled stale event, not a network replay.
        # The old ACK itself was captured from the real sender.
        b.evaluate("wire => window.__rtcReplayRetiredCallback(wire)", actual_ack)
        assert b.evaluate("window.__rtcCancelAckCount()") == before
        stale = b.evaluate("window.__rtcReceiveEvidence()")
        assert stale["sameJob"] and stale["sameChannel"] and stale["received"] == prefix and stale["receiving"], stale
        # Repeat the real earlier ACK over the currently verified ordered RTC path.
        # This deliberate duplicate control must not cancel the new retry.
        assert a.evaluate("wire => window.__rtcSendLateAck(wire)", actual_ack)
        b.wait_for_function("count => window.__rtcCancelAckCount() > count", arg=before, timeout=8000)
        late = b.evaluate("window.__rtcReceiveEvidence()")
        assert late["sameJob"] and late["sameChannel"] and late["received"] == prefix and late["receiving"], late
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    verify_ordinary_download(b, row(names[1]), *fixtures[1])
    verify_ordinary_download(b, row(names[0]), *fixtures[0])
    requests = a.evaluate("window.__rtcEndBatch()")
    assert requests == [[1,0],[2,0],[3,0],[4,0],[2,0]], requests
    outcomes = b.evaluate("names => window.__rtcBatchOutcomes(names)", names)
    assert all(r["phase"] == "verified" and r["saveReady"] and r["receivedAllBytes"] for r in outcomes), outcomes
    assert outcomes[1]["resumedBytes"] == outcomes[1]["resumeCount"] == 0, outcomes
    assert b.evaluate("window.__rtcReceiptRetained()")
    final = b.evaluate("names => window.__rtcQueueEvidence(names)", names)
    assert final["total"] == final["unique"] == final["verified"] == 4 and not final["active"] and final["remaining"] == 0, final
    print("ORDINARY_CANCEL_RETRY", json.dumps({"scope":"same-host-native-chromium-normal-entry",
          "requests":requests, "cancelAckWaitedForSourceUnwind":True, "retiredCallbackIgnored":True,
          "duplicateWireAckIgnored":True, "manualRetryOffset":0, "downloadsByteAndSha256Verified":4,
          "firstReceiptRetained":True, "zeroByteSaved":True, "controlledSocketClose":True}), flush=True)
    return "passed"


def withdrawal_queue_attempt(a, b, *, mixed_release=False):
    # A sender withdraws a file during an outstanding read. Hold the read
    # briefly after the receiver sees withdrawal to exercise its queue barrier.
    prefix = 256 * 1024
    fixtures = [("withdraw-prior.bin", b"retained prior download"),
                ("withdraw-target.bin", b"W" * (3 * prefix + 17)),
                ("withdraw-next.bin", b"Q" * 16385),
                ("withdraw-empty.bin", b"")]
    names = [name for name, _ in fixtures]
    a.evaluate("names => window.__rtcObserveBatch(names)", names)
    a.locator("#send-files").set_input_files([
        {"name": name, "mimeType": "application/octet-stream", "buffer": data}
        for name, data in fixtures])
    def row(name):
        return b.locator("#incoming-requests .file-row").filter(has_text=name)
    row(names[0]).get_by_role("button", name="接收", exact=True).click(timeout=8000)
    verify_ordinary_download(b, row(names[0]), *fixtures[0])
    b.evaluate("name => window.__rtcRememberReceipt(name)", names[0])
    a.evaluate("name => window.__rtcGateSource(name)", names[1])
    b.locator("#incoming-requests").get_by_role("button", name="接收全部 (3)", exact=True).click(timeout=8000)
    a.wait_for_function("() => window.__rtcSourceHeld()", timeout=8000)
    b.wait_for_function("""offset => {
        const e=window.__rtcReceiveEvidence();
        return e.receiving && e.received===offset && e.native && e.verified;
    }""", arg=prefix, timeout=8000)
    if mixed_release:
        mixed_pinned = b.evaluate("window.__rtcPinReceive()")
        drain_before = b.evaluate("window.__rtcDrainSnapshot()")
    next_requested_while_held = False
    try:
        a.locator("#sent-files .file-row").filter(has_text=names[1]).get_by_role(
            "button", name="撤回", exact=True).click()
        a.wait_for_function("() => window.__rtcSending().some(s=>s.native && s.cancelled)", timeout=8000)
        b.wait_for_function("names => window.__rtcBatchOutcomes(names)[1].phase === 'withdrawn'",
                            arg=names, timeout=8000)
        if mixed_release:
            a.wait_for_function("() => window.__rtcOldSendCancelled()", timeout=8000)
            drain_held = b.evaluate("window.__rtcDrainSnapshot()")
            assert drain_held["drainPending"] and drain_held["drainRequestsSent"] > drain_before["drainRequestsSent"], drain_held
            assert drain_held["drainAcksReceived"] == drain_before["drainAcksReceived"], drain_held
        try:
            a.wait_for_function("() => window.__rtcBatchRequests().length>2", timeout=1200)
            next_requested_while_held = True
            # Wait for the resulting guarded terminal or queued status before releasing.
            b.wait_for_function("names => window.__rtcBatchOutcomes(names)[2].phase==='failed'",
                                arg=names, timeout=1500)
        except PlaywrightTimeout:
            pass
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    b.wait_for_function("""names=>{
        const q=window.__rtcQueueEvidence(names);
        return !q.active && q.remaining===0;
    }""", arg=names, timeout=45000)
    b.wait_for_function("() => !window.__rtcSending().length", timeout=8000)
    a.wait_for_function("() => !window.__rtcSending().length", timeout=8000)
    # Queue/sender emptiness can occur between jobs or before the final async
    # checksum settles. Snapshot only terminal outcomes, including failures:
    # waiting for all verified here would conceal the pre-fix sender-busy race.
    b.wait_for_function("""names => {
        const outcomes=window.__rtcBatchOutcomes(names);
        return [0,2,3].every(i=>['verified','failed'].includes(outcomes[i]?.phase))
            && outcomes[1]?.phase==='withdrawn';
    }""", arg=names, timeout=45000)
    outcomes = b.evaluate("names => window.__rtcBatchOutcomes(names)", names)
    assert outcomes[1]["phase"] == "withdrawn" and not outcomes[1]["saveReady"], outcomes
    assert row(names[1]).get_by_role("button", name="重试", exact=True).count() == 0
    assert b.evaluate("window.__rtcReceiptRetained()")
    verify_ordinary_download(b, row(names[0]), *fixtures[0])
    before = a.evaluate("window.__rtcBatchRequests()")
    before_phases = [(r["phase"],r["failure"]) for r in outcomes]
    # If the composed queue failed, preserve the evidence and test explicit
    # per-file Retry after the old sender unwinds. This is not automatic success.
    for index in (2,3):
        if outcomes[index]["phase"] == "failed":
            retry = row(names[index]).get_by_role("button", name="重试", exact=True)
            retry.click(timeout=8000)
        verify_ordinary_download(b, row(names[index]), *fixtures[index])
    after = a.evaluate("window.__rtcEndBatch()")
    final = b.evaluate("names => window.__rtcBatchOutcomes(names)", names)
    assert [r["phase"] for r in final] == ["verified","withdrawn","verified","verified"], final
    assert not final[1]["saveReady"] and b.evaluate("window.__rtcReceiptRetained()")
    print("ORDINARY_WITHDRAW_QUEUE", json.dumps({"scope":"same-host-native-chromium-normal-entry",
          "nextRequestedWhileOldReadHeld":next_requested_while_held,
          "beforeRequests":before,"beforePhases":before_phases,"afterRequests":after,
          "withdrawnNoRetry":True,"priorReceiptRetained":True,
          "otherDownloadsByteAndSha256Verified":3}), flush=True)
    assert before_phases == [("verified",None),("withdrawn",None),("verified",None),("verified",None)], (
        "unrelated queued receive failed during an active sender withdrawal", before_phases)
    assert before == after == [[1,0],[2,0],[3,0],[4,0]], (before,after)
    if mixed_release:
        drain_after = b.evaluate("window.__rtcDrainSnapshot()")
        path = b.evaluate("name => window.__rtcStallResult(name)", names[1])
        assert all(path[k] for k in ("sameJob","sameSocket","samePeer","sameChannel","native","verified")), path
        assert path["disconnects"] == mixed_pinned["disconnects"], path
        assert not next_requested_while_held, before_phases
        assert not drain_after["drainPending"] and not drain_after["drainFailed"], drain_after
        assert 1 <= drain_after["drainRequestsSent"] - drain_before["drainRequestsSent"] <= 3, drain_after
        assert drain_after["drainAcksReceived"] - drain_before["drainAcksReceived"] == 1, drain_after
        assert drain_after["drainAckDisposition"]["accepted"] - drain_before["drainAckDisposition"]["accepted"] == 1, drain_after
        print("MIXED_ORDINARY_WITHDRAW_ACK", json.dumps({
              "requests":after,"phases":[r["phase"] for r in final],
              "drainRequests":drain_after["drainRequestsSent"]-drain_before["drainRequestsSent"],
              "drainAcks":1,"acceptedAcks":1,"oldReadHeldBeforeAck":True,
              "withdrawnNoRetry":True,"priorReceiptRetained":True,
              "downloadsByteAndSha256Verified":3,**path}), flush=True)
    else:
        idle_catalog_withdrawal_attempt(a,b)
    return "passed"



def idle_catalog_withdrawal_attempt(a, b):
    # No additional peers/joins or live network probing. Use the original
    # native RTC path and simulate only one controller's readiness latch.
    def row(name):
        return b.locator("#incoming-requests .file-row").filter(has_text=name)
    for side, paused in (("receiver", b), ("sender", a)):
        fixtures = [(f"idle-{side}-partial.bin", b"withdraw partial"),
                    (f"idle-{side}-keep.bin", b"valid kept copy"),
                    (f"idle-{side}-whole.bin", b"withdraw entire offer")]
        names = [name for name, _ in fixtures]
        # Two ordinary offers, so one removal is partial and the other whole.
        a.locator("#send-files").set_input_files([
            {"name": name, "mimeType": "application/octet-stream", "buffer": data}
            for name, data in fixtures[:2]])
        for name in names[:2]:
            row(name).wait_for(timeout=8000)
        name, data = fixtures[2]
        a.locator("#send-files").set_input_files(
            [{"name": name, "mimeType": "application/octet-stream", "buffer": data}])
        row(name).wait_for(timeout=8000)
        assert b.evaluate("window.__rtcReceiptRetained()")
        for page in (a,b):
            page.evaluate("window.__rtcIdleCatalogPin()")
        prior_jobs=b.evaluate("window.__rtcIdleCatalogEvidence().jobs")
        paused.evaluate("window.__rtcIdleCatalogHold()")
        assert not paused.evaluate("window.__rtcIdleCatalogEvidence().ready")
        for name in (names[0],names[2]):
            a.locator("#sent-files .file-row").filter(has_text=name).get_by_role(
                "button",name="撤回",exact=True).click()
        if side=="receiver":
            # Confirm the actual ordered notices arrived while the latch was
            # closed, not merely after a scheduling delay on restoration.
            b.wait_for_function("window.__rtcIdleCatalogEvidence().receivedWhileUnready===2",timeout=8000)
        else:
            assert all(row(name).count()==1 for name in (names[0],names[2]))
        paused.evaluate("window.__rtcIdleCatalogRestore()")
        for page in (a,b):
            page.wait_for_function("window.__rtcIdleCatalogEvidence().ready",timeout=15000)
            proof=page.evaluate("window.__rtcIdleCatalogEvidence()")
            assert all(proof[k] for k in ("sameSocket","samePeer","sameChannel","native","verified","remoteReady")),proof
        b.wait_for_function("""names=>{
            const e=window.__rtcIdleCatalogEvidence();
            return e.names.includes(names[1]) && !e.names.includes(names[0]) && !e.names.includes(names[2]);
        }""",arg=names,timeout=8000)
        assert row(names[0]).count()==row(names[2]).count()==0
        assert b.evaluate("window.__rtcIdleCatalogEvidence().jobs")==prior_jobs
        row(names[1]).get_by_role("button",name="接收",exact=True).click(timeout=8000)
        verify_ordinary_download(b,row(names[1]),*fixtures[1])
        assert b.evaluate("window.__rtcReceiptRetained()")
        print("ORDINARY_IDLE_CATALOG_WITHDRAWAL",json.dumps({
            "controlledReadinessLoss":side,"sameNativePeerAndChannel":True,
            "partialAndWholeWithdrawn":True,"autoReceiveStarted":False,
            "retainedPriorCopy":True,"keepDownloadByteAndSha256Verified":True,
            "scope":"same-host native Chromium, readiness latch injection not natural LAN disconnect"}),flush=True)


def withdrawal_replacement_attempt(a, b):
    # Hold the *actual* old Blob read across all three natural drain timers,
    # fresh verified channel and two unaffected downloads. This exercises
    # withdrawal specifically, not active-job prefix resumption.
    prefix = 256 * 1024
    fixtures = [("withdraw-drain-prior.bin", b"retained verified copy"),
                ("withdraw-drain-target.bin", b"W" * (3 * prefix + 17)),
                ("withdraw-drain-next.bin", bytes(range(251)) * 3000 + b"!"),
                ("withdraw-drain-empty.bin", b"")]
    names = [name for name, _ in fixtures]
    a.evaluate("names => window.__rtcObserveBatch(names)", names)
    a.locator("#send-files").set_input_files([
        {"name": name, "mimeType": "application/octet-stream", "buffer": data}
        for name, data in fixtures])
    def row(name):
        return b.locator("#incoming-requests .file-row").filter(has_text=name)
    row(names[0]).get_by_role("button", name="接收", exact=True).click(timeout=8000)
    verify_ordinary_download(b, row(names[0]), *fixtures[0])
    b.evaluate("name => window.__rtcRememberReceipt(name)", names[0])
    a.evaluate("name => window.__rtcGateSource(name)", names[1])
    b.locator("#incoming-requests").get_by_role("button", name="接收全部 (3)", exact=True).click(timeout=8000)
    a.wait_for_function("() => window.__rtcSourceHeld()", timeout=8000)
    b.wait_for_function("""offset => {
        const e=window.__rtcReceiveEvidence();
        return e.receiving && e.received===offset && e.native && e.verified;
    }""", arg=prefix, timeout=8000)
    pinned = b.evaluate("window.__rtcPinReceive()")
    before = b.evaluate("window.__rtcDrainSnapshot()")
    b.evaluate("window.__rtcCaptureChannelCallback()")
    try:
        a.locator("#sent-files .file-row").filter(has_text=names[1]).get_by_role(
            "button", name="撤回", exact=True).click()
        b.wait_for_function("names => window.__rtcBatchOutcomes(names)[1].phase==='withdrawn'",
                            arg=names, timeout=8000)
        a.wait_for_function("() => window.__rtcOldSendCancelled()", timeout=8000)
        assert a.evaluate("window.__rtcBatchRequests()") == [[1,0],[2,0]]
        b.wait_for_function("() => window.__rtcClosedTransfers().some(t=>t.drainReconnects)",
                            timeout=35000)
        history = b.evaluate("window.__rtcClosedTransfers()")
        closed = next(t for t in reversed(history) if t.get("drainReconnects"))
        assert closed["drainRequestsSent"] - before["drainRequestsSent"] == 3, closed
        assert closed.get("drainAcksReceived", 0) == before["drainAcksReceived"], closed
        assert closed["requestsSent"] == before["requestsSent"], closed
        b.wait_for_function("""name => {
            const e=window.__rtcStallResult(name);
            return e.sameJob && e.sameSocket && !e.samePeer && !e.sameChannel &&
                e.native && e.verified;
        }""", arg=names[1], timeout=45000)
        # Downloads and byte/SHA evidence must precede releasing the old read.
        for name, data in fixtures[2:]:
            verify_ordinary_download(b, row(name), name, data)
        replacement = b.evaluate("name => window.__rtcStallResult(name)", names[1])
        assert replacement["disconnects"] == pinned["disconnects"], replacement
        assert replacement["sameJob"] and replacement["sameSocket"] and replacement["verified"] and replacement["native"], replacement
        assert not replacement["samePeer"] and not replacement["sameChannel"], replacement
        assert a.evaluate("window.__rtcSourceHeld() && !window.__rtcHeldReadFinished()")
        actual_withdraw = a.evaluate("window.__rtcActualWithdraw()")
        assert actual_withdraw and json.loads(actual_withdraw)["kind"] == "file-withdraw"
        assert a.evaluate("window.__rtcBatchRequests()") == [[1,0],[2,0],[3,0],[4,0]]
        terminal = b.evaluate("names => window.__rtcBatchOutcomes(names)", names)
        assert [r["phase"] for r in terminal] == ["verified","withdrawn","verified","verified"], terminal
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    a.wait_for_function("() => window.__rtcHeldReadFinished()", timeout=8000)
    # Replay the actual captured control through the retired callback only,
    # after the old source resolves; this is a controlled stale event.
    b.evaluate("wire => window.__rtcReplayRetiredCallback(wire)", actual_withdraw)
    verify_ordinary_download(b, row(names[0]), *fixtures[0])
    requests = a.evaluate("window.__rtcEndBatch()")
    outcomes = b.evaluate("names => window.__rtcBatchOutcomes(names)", names)
    evidence = b.evaluate("names => window.__rtcQueueEvidence(names)", names)
    assert requests == [[1,0],[2,0],[3,0],[4,0]], requests
    assert [r["phase"] for r in outcomes] == ["verified","withdrawn","verified","verified"], outcomes
    assert not outcomes[1]["saveReady"] and outcomes[1]["receivedAllBytes"] is False, outcomes
    assert row(names[1]).get_by_role("button", name="重试", exact=True).count() == 0
    assert b.evaluate("window.__rtcReceiptRetained()")
    assert evidence["total"] == evidence["unique"] == 4 and evidence["verified"] == 3 and not evidence["active"] and evidence["remaining"] == 0, evidence
    print("ORDINARY_WITHDRAW_REPLACEMENT", json.dumps({
          "scope":"same-host-native-chromium-normal-entry", "drainRequests":3,"drainAcks":0,
          "oldReadHeldUntilOtherDownloads":True,"oldReadResolvedAfterReplacement":True,
          "retiredWithdrawalCallbackReplayed":True,"withdrawnNoRetry":True,
          "priorReceiptRetained":True,"otherDownloadsByteAndSha256Verified":3,
          "requests":requests,"phases":[r["phase"] for r in outcomes],**replacement}), flush=True)
    return "passed"



def source_confirmation_attempt(a, b):
    prefix = 256 * 1024
    fixtures = [("source-prior.bin", b"already verified copy"),
                ("source-active.bin", b"A" * (3 * prefix + 17)),
                ("source-queued.bin", b"queued source content")]
    names = [name for name, _ in fixtures]
    a.evaluate("names => window.__rtcObserveBatch(names)", names)
    a.locator("#send-files").set_input_files([
        {"name": name, "mimeType": "application/octet-stream", "buffer": data}
        for name, data in fixtures])
    rows = b.locator("#incoming-requests .file-row")
    prior = rows.filter(has_text=names[0])
    prior.get_by_role("button", name="接收", exact=True).click(timeout=8000)
    verify_ordinary_download(b, prior, *fixtures[0])
    b.evaluate("name => window.__rtcRememberReceipt(name)", names[0])
    def open_follower(owner):
        follower = owner.context.new_page()
        follower.goto(BASE + "/")
        follower.locator("#room-code-input").fill(owner.locator("#room-code-input").input_value())
        follower.locator("#enter-room").click()
        follower.locator("#room-screen").wait_for(state="visible",timeout=10000)
        view=follower.evaluate("window.__rtcExitView()")
        assert view["follower"] and not view["signal"],view
        return follower
    sender_follower = open_follower(a)
    a.evaluate("name => window.__rtcGateSource(name)", names[1])
    b.get_by_role("button", name="接收全部 (2)", exact=True).click(timeout=8000)
    a.wait_for_function("() => window.__rtcSourceHeld()", timeout=8000)
    b.wait_for_function("""() => {
        const e=window.__rtcReceiveEvidence();
        return e.receiving && e.received===256*1024 && e.native && e.verified;
    }""", timeout=8000)
    def cancel_exit(page, expected):
        page.locator("#leave-room").click()
        page.locator("#action-confirmation").wait_for(state="visible", timeout=5000)
        assert page.locator("#action-confirm-message").inner_text()==expected
        page.locator("#action-confirm-cancel").click()
        assert page.locator("#room-screen").is_visible()
    # User-facing Exit must protect both directions of the normal in-flight
    # transfer and the prior verified cache without altering the jobs.
    work = "未完成的传输将中断。"
    cache = "退出将清除接收缓存，请确认所需文件已保存。"
    cancel_exit(a, work)
    sender_follower.wait_for_function("window.__rtcExitView().sending",timeout=5000)
    cancel_exit(sender_follower, work)
    sender_follower.close()
    cancel_exit(b, work + cache)
    assert a.evaluate("window.__rtcSourceHeld()")
    assert b.evaluate("window.__rtcReceiptRetained()")
    assert b.evaluate("names=>window.__rtcQueueEvidence(names).remaining", names)==1
    b.evaluate("window.__rtcPinReceive()")
    try:
        a.evaluate("window.__rtcLoseOwnSession()")
        try:
            a.wait_for_function("() => window.__rtcNewLocalMembership()", timeout=15000)
        except PlaywrightTimeout:
            print("SOURCE_CONFIRMATION_JOIN_TIMEOUT",json.dumps(
                a.evaluate("window.__rtcOwnSessionProgress()")),flush=True)
            raise
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    for page in (a,b):
        page.wait_for_function("""() => {
            const peers=window.__rtcEvidence().peers;
            return peers.length===1 && peers[0].native && peers[0].verified &&
                peers[0].ready && peers[0].remoteReady;
        }""", timeout=45000)
    # Each old record stays in its own offline group; the fresh session has
    # ordinary selectable rows. The prior verified copy remains downloadable.
    groups = b.locator("#incoming-requests .request")
    old_group = groups.filter(has=b.get_by_text("已离线设备", exact=True))
    new_group = groups.filter(has_not=b.get_by_text("已离线设备", exact=True))
    notice = "暂时无法确认是原发送设备。请确认来源后重新接收。"
    old_group.get_by_text(notice, exact=False).first.wait_for(timeout=8000)
    assert old_group.get_by_text(notice, exact=False).count()==2
    assert b.evaluate("window.__rtcOriginalReceiveRetained()")
    assert b.evaluate("window.__rtcReceiptRetained()")
    outcomes = b.evaluate("names=>window.__rtcBatchOutcomes(names)", names)
    assert [o["phase"] for o in outcomes]==["verified","failed","failed"], outcomes
    assert [o["failure"] for o in outcomes]==[None,"source-unconfirmed","source-unconfirmed"], outcomes
    assert a.evaluate("window.__rtcBatchRequests()")==[[1,0],[2,0]]
    assert not b.evaluate("names=>window.__rtcQueueEvidence(names).active", names)
    # Check the actual related-row text in English and Chinese, then use the
    # existing explicit Receive controls. No extra prompt affects normal use.
    b.locator("#room-language").click()
    english_old = groups.filter(has=b.get_by_text("Offline device", exact=True))
    assert english_old.get_by_text(
        "The original sender could not be verified. Confirm the source and receive again.",
        exact=False).count()==2
    b.locator("#room-language").click()
    for name, payload in fixtures[1:]:
        row = new_group.locator(".file-row").filter(has_text=name)
        row.get_by_role("button", name="接收", exact=True).click(timeout=8000)
        verify_ordinary_download(b, row, name, payload)
    assert a.evaluate("window.__rtcEndBatch()")==[[1,0],[2,0],[2,0],[3,0]]
    assert b.evaluate("window.__rtcReceiptRetained()")
    verify_ordinary_download(b, old_group.locator(".file-row").filter(has_text=names[0]), *fixtures[0])
    print("ORDINARY_SOURCE_CONFIRMATION",json.dumps({
        "scope":"same-host native Chromium normal entry; controlled own-session loss",
        "newMemberAllocatedByServer":True,"automaticNewSourceRequests":0,
        "originalReceiveRecordsRetained":True,"verifiedPriorReceiptRetained":True,
        "localizedRelatedRowNotice":True,"explicitFreshReceivesFromZero":2,
        "downloadsByteAndSha256Verified":3}),flush=True)
    # Hold a real, confirmed mirror cleanup across an explicit owner clear
    # and an ordinary re-receive of the same still-shared file. Native RTC,
    # SHA verification, download and confirmation buttons remain genuine.
    cache_name, cache_payload = fixtures[1]
    cache_follower = open_follower(b)
    cache_row = b.locator("#incoming-requests .file-row").filter(has_text=cache_name).filter(
        has=b.locator("a.download-link"))
    cache_row.locator("a.download-link").wait_for(timeout=10000)
    old_generation = b.evaluate("name=>window.__rtcReceiptGeneration(name)",cache_name)
    assert old_generation
    cache_follower.wait_for_function(
        "name=>window.__rtcReceiptGeneration(name)",arg=cache_name,timeout=5000)
    def clear_cache(page, accept):
        page.locator("#clear-download-cache").click()
        page.locator("#action-confirmation").wait_for(state="visible",timeout=5000)
        page.locator("#action-confirm-accept" if accept else "#action-confirm-cancel").click()
    cache_follower.evaluate("window.__rtcHoldCleanup()")
    clear_cache(cache_follower, True)
    cache_follower.wait_for_function("window.__rtcHeldCleanup().length>0",timeout=5000)
    held = cache_follower.evaluate("window.__rtcHeldCleanup()")
    assert any(action.get("receiveGeneration")==old_generation for action in held), held
    clear_cache(b, True)
    b.locator("#incoming-requests a.download-link").first.wait_for(state="hidden",timeout=10000)
    new_row = b.locator("#incoming-requests .file-row").filter(has_text=cache_name)
    new_row.get_by_role("button",name="接收",exact=True).click(timeout=8000)
    verify_ordinary_download(b,new_row,cache_name,cache_payload)
    new_generation=b.evaluate("name=>window.__rtcReceiptGeneration(name)",cache_name)
    assert new_generation and new_generation!=old_generation
    cache_follower.wait_for_function(
        "([name,g])=>window.__rtcReceiptGeneration(name)===g",arg=[cache_name,new_generation],timeout=10000)
    b.evaluate("window.__rtcObserveCleanup()")
    cache_follower.evaluate("window.__rtcReleaseCleanup()")
    b.wait_for_function("count=>window.__rtcCleanupCount===count",arg=len(held),timeout=5000)
    verify_ordinary_download(b,new_row,cache_name,cache_payload)
    mirror_row=cache_follower.locator("#incoming-requests .file-row").filter(has_text=cache_name)
    verify_ordinary_download(cache_follower,mirror_row,cache_name,cache_payload)
    clear_cache(cache_follower,False)
    assert mirror_row.locator("a.download-link").is_visible()
    clear_cache(cache_follower,True)
    b.wait_for_function("name=>!window.__rtcReceiptGeneration(name)",arg=cache_name,timeout=5000)
    mirror_row.locator("a.download-link").wait_for(state="hidden",timeout=5000)
    cache_follower.close()
    print("ORDINARY_CACHE_GENERATION",json.dumps({
        "scope":"same-host native Chromium normal entry; controlled local BroadcastChannel action delay",
        "oldConfirmedCommandsDelivered":len(held),"newReceiveGenerationDistinct":True,
        "newReceiptRetained":True,"downloadsByteAndSha256Verified":3,
        "mirrorCancelPreservedReceipt":True,"currentMirrorConfirmationClearedReceipt":True}),flush=True)
    # A newly verified empty file is still only a browser-local copy.
    empty_name = "exit-empty.bin"
    a.locator("#send-files").set_input_files([
        {"name":empty_name,"mimeType":"application/octet-stream","buffer":b""}])
    empty = b.locator("#incoming-requests .file-row").filter(has_text=empty_name)
    empty.get_by_role("button",name="接收",exact=True).click(timeout=8000)
    empty.locator("a.download-link").wait_for(timeout=10000)
    # No extra server member: a same-profile mirror receives the existing
    # snapshot/blob inventory and can cancel or confirm the same group exit.
    follower = open_follower(b)
    mirror_empty = follower.locator("#incoming-requests .file-row").filter(has_text=empty_name)
    mirror_empty.locator("a.download-link").wait_for(timeout=10000)
    cancel_exit(follower, cache)
    assert b.locator("#room-screen").is_visible()
    verify_ordinary_download(follower,mirror_empty,empty_name,b"")
    follower.locator("#room-language").click()
    english_cache = "Exiting will clear receive caches. Make sure you have saved the files you need."
    cancel_exit(follower, english_cache)
    # Clicking Save does not acknowledge OS persistence; the warning remains
    # until the copies are cleared. Confirmed exit uses the existing group exit.
    urls = [empty.locator("a.download-link").get_attribute("href"),
            mirror_empty.locator("a.download-link").get_attribute("href")]
    follower.locator("#leave-room").click()
    assert follower.locator("#action-confirm-message").inner_text()==english_cache
    follower.locator("#action-confirm-accept").click()
    for page,url in zip((b,follower),urls):
        page.locator("#home-screen").wait_for(state="visible", timeout=10000)
        # The hidden owner-room DOM may remain until re-entry; prove the
        # actual local receipt state and former download URL were released.
        assert page.evaluate("window.__rtcExitView().jobs")==0
        assert page.evaluate("async url=>{try{await fetch(url);return false;}catch{return true;}}",url)
    a.locator("#peer-list .device-row").wait_for(state="hidden",timeout=10000)
    assert a.locator("#room-screen").is_visible()
    a.locator("#leave-room").click()
    a.locator("#home-screen").wait_for(state="visible",timeout=10000)
    follower.close()
    print("ORDINARY_EXIT_CONFIRMATION",json.dumps({
        "scope":"same-host native Chromium normal entry",
        "senderWarning":True,"mirrorSenderWarning":True,"activeQueueAndCacheWarning":True,
        "mirrorCacheWarningZhEn":True,"cancelPreservedPairingAndReceipts":True,
        "zeroByteDownloadByteAndSha256Verified":True,"mirrorConfirmedWholeGroupExit":True,
        "independentPeerStayedUntilIdleExit":True}),flush=True)
    return "passed"


def mixed_ordinary_attempt(a, b):
    # Both pages open the *same* ordinary local signalling origin. Only A
    # serves the pinned older app blob, representing an already-open old tab.
    assert a.evaluate("window.__rtcFixtureAppBlob") == PREVIOUS_APP_BLOB
    assert b.evaluate("window.__rtcFixtureAppBlob") == CURRENT_APP_BLOB
    print("MIXED_ORDINARY_RELEASES", json.dumps({
          "oldRelease": PREVIOUS_APP_RELEASE, "oldAppBlob": PREVIOUS_APP_BLOB,
          "updatedRelease":"handoff-deadline-candidate", "formalAppBlob":FORMAL_APP_BLOB,
          "updatedAppBlob":CURRENT_APP_BLOB, "sameSignallingOrigin":True,
          "scope":"same-host-native-chromium-normal-entry"}), flush=True)
    assert withdrawal_queue_attempt(a, b, mixed_release=True) == "passed"
    # Verify ordinary send/save in the reverse direction as a separate case.
    # Do not claim that the old receiver has the *new* withdrawal queue fix.
    name, data = "mixed-reverse-basic.bin", bytes(range(253)) * 17000 + b"!"
    b.locator("#send-files").set_input_files([
        {"name":name, "mimeType":"application/octet-stream", "buffer":data}])
    row = a.locator("#incoming-requests .file-row").filter(has_text=name)
    row.get_by_role("button", name="接收", exact=True).click(timeout=8000)
    verify_ordinary_download(a, row, name, data)
    evidence = a.evaluate("names => window.__rtcBatchOutcomes(names)", [name])[0]
    assert evidence["phase"]=="verified" and evidence["receivedAllBytes"] and evidence["saveReady"], evidence
    print("MIXED_ORDINARY_REVERSE", json.dumps({
          "sender":"updated","receiver":"previous","downloadsByteAndSha256Verified":1,
          "size":len(data), "phase":evidence["phase"]}), flush=True)
    return "passed"


def midpath_recovery_attempt(a, b):
    endpoints = [(a, b), (b, a)]
    initial = [page.evaluate("() => window.__rtcCurrentMidPath()") for page, _ in endpoints]
    print("MIDPATH_RTC_STAGE", json.dumps({"stage": "active-preflight", "endpoints": initial}), flush=True)
    for (sender, receiver), sample in zip(endpoints, initial):
        if sample["eligible"]:
            break
    else:
        print("MIDPATH_RTC_BLOCKED: eligible active selected pair unavailable", flush=True)
        return "blocked"
    name = "native-midpath-recovery.bin"
    payload = b"A" * (256 * 1024) + b"B" * (256 * 1024) + b"C" * 19
    row, pinned = stage_gated_receive(sender, receiver, name, payload)

    def stage(label):
        after = {"stage": label, "sender": sender.evaluate("() => window.__rtcMidPathEvidence()"),
                 "receiver": receiver.evaluate("name => window.__rtcStallResult(name)", name)}
        print("MIDPATH_RTC_STAGE", json.dumps(after), flush=True)
        return after["sender"], after["receiver"]

    try:
        armed = sender.evaluate("() => window.__rtcArmMidPath()")
        print("MIDPATH_RTC_STAGE", json.dumps({"stage": "source-held", "bytes": pinned["received"],
                                              "activeSender": armed}), flush=True)
    finally:
        sender.evaluate("window.__rtcReleaseSource()")
    if not armed["eligible"]:
        verify_ordinary_download(receiver, row, name, payload)
        print("MIDPATH_RTC_BLOCKED: selected pair changed before fault; baseline file saved", flush=True)
        return "blocked"
    try:
        sender.wait_for_function("() => window.__rtcMidPathEvidence().reconnects === 1", timeout=15000)
    except PlaywrightTimeout:
        observed, result = stage("wait-reconnect-timeout")
        if not observed["samples"] and observed["otherNativeSamples"] and result["saved"] and result["samePeer"]:
            verify_ordinary_download(receiver, row, name, payload)
            print("MIDPATH_RTC_BLOCKED: no eligible fault sample; unchanged channel file saved", flush=True)
            return "blocked"
        raise
    stage("old-channel-reconnect-requested")
    try:
        verify_ordinary_download(receiver, row, name, payload)
    except PlaywrightTimeout:
        stage("download-timeout")
        raise
    observed, result = stage("download-verified")
    assert all(result[k] for k in ("sameSocket","sameJob","verified","native","saved")), result
    assert not result["samePeer"] and not result["sameChannel"], result
    assert result["disconnects"] == pinned["disconnects"], result
    assert result["resumedBytes"] == 512 * 1024 and result["resumeCount"] == 1, result
    assert observed["samples"] >= 9 and observed["oldChannel"] == "closed", observed
    print("PASS: native RTC replaced the rejected path and stored exact resumed bytes", flush=True)
    return "passed"

def midpath_boundary_attempt(a, b):
    initial = [page.evaluate("() => window.__rtcCurrentMidPath()") for page in (a, b)]
    print("MIDPATH_BOUNDARY_RTC_STAGE", json.dumps({"stage": "initial-native", "endpoints": initial}), flush=True)
    if not all(row["pathAllowed"] and row["attempt"] < 4 for row in initial):
        print("MIDPATH_BOUNDARY_RTC_BLOCKED: approved native path or retry budget unavailable", flush=True)
        return "blocked"
    name = "native-midpath-boundary.bin"
    payload = b"A" * (256 * 1024) + b"B" * (256 * 1024) + b"C" * 19
    row, pinned = stage_gated_receive(a, b, name, payload)
    try:
        a.evaluate("() => window.__rtcArmMidPathBoundary()")
    finally:
        a.evaluate("window.__rtcReleaseSource()")
    try:
        a.wait_for_function("() => window.__rtcMidPathBoundaryEvidence().reconnects === 1", timeout=15000)
        verify_ordinary_download(b, row, name, payload)
    finally:
        sender = a.evaluate("() => window.__rtcMidPathBoundaryEvidence()")
        receiver = b.evaluate("name => window.__rtcStallResult(name)", name)
        print("MIDPATH_BOUNDARY_RTC_STAGE", json.dumps({"stage": "download-check", "sender": sender,
                                                       "receiver": receiver}), flush=True)
    for key in ("fired","sameSocket","newPeer","newChannel","oldClosed","native"):
        assert sender[key], sender
    assert sender["reconnects"] == 1, sender
    assert all(receiver[k] for k in ("sameSocket","sameJob","verified","native","saved")), receiver
    assert not receiver["samePeer"] and not receiver["sameChannel"], receiver
    assert receiver["disconnects"] == pinned["disconnects"], receiver
    assert pinned["received"] == 256 * 1024, pinned
    assert receiver["resumedBytes"] == 512 * 1024 and receiver["resumeCount"] == 1, receiver
    replacement = [page.evaluate("() => window.__rtcCurrentMidPath()") for page in (a, b)]
    assert all(s["pathAllowed"] and s["ready"] and s["attempt"] > start["attempt"]
               for s, start in zip(replacement, initial)), replacement
    print("MIDPATH_BOUNDARY_NATIVE_SAVE", json.dumps({"resumeOffset": receiver["resumedBytes"],
          "bytes": len(payload), "sha256Verified": True, "replacementRoutes": [s["activeRoute"] for s in replacement],
          "scope": "injected negative controller result, not natural ICE reclassification"}), flush=True)
    return "passed"


def midpath_bidirectional_attempt(a, b):
    marker = "MIDPATH_BIDIRECTIONAL_RTC_STAGE"
    initial = [page.evaluate("() => window.__rtcCurrentMidPath()") for page in (a, b)]
    print(marker, json.dumps({"stage": "initial-native", "endpoints": initial}), flush=True)
    if not all(row["pathAllowed"] and row["attempt"] < 4 for row in initial):
        print("MIDPATH_BIDIRECTIONAL_RTC_BLOCKED: approved native path or retry budget unavailable", flush=True)
        return "blocked"
    batch = 256 * 1024
    a_name, b_name = "native-bidirectional-a.bin", "native-bidirectional-b.bin"
    a_payload = b"A" * batch + b"B" * batch + b"C" * 19
    b_payload = b"X" * batch + b"Y" * batch + b"Z" * 23
    try:
        a_row, pinned_b = stage_gated_receive(a, b, a_name, a_payload)
        b_row, pinned_a = stage_gated_receive(b, a, b_name, b_payload)
        assert all(pinned["received"] == batch and pinned["sameSocket"] and pinned["sameJob"]
                   for pinned in (pinned_a, pinned_b)), (pinned_a, pinned_b)
        assert not a_row.locator("a.download-link").count() and not b_row.locator("a.download-link").count()
        a.evaluate("() => window.__rtcArmMidPathBoundary(true)")
        a.evaluate("() => window.__rtcReleaseSource()")
        # The second A batch was verified before its read was held. Stop at
        # the next checkpoint and wait for B's accepted bytes, not A's sends.
        a.wait_for_function("() => window.__rtcMidPathBoundaryHeld()", timeout=10000)
        b.wait_for_function("""() => {
            const e=window.__rtcReceiveEvidence();
            return e.sameSocket && e.samePeer && e.sameChannel && e.sameJob &&
                   e.receiving && e.received===512*1024;
        }""", timeout=10000)
        a.evaluate("() => window.__rtcReleaseMidPathBoundary()")
        a.wait_for_function("() => window.__rtcMidPathBoundaryEvidence().reconnects===1", timeout=10000)
        retained = []
        for page, prefix in ((a, batch), (b, 2 * batch)):
            page.wait_for_function("""() => {
                const e=window.__rtcMidPathRetainedReceive();
                return e.oldClosed && e.recovering;
            }""", timeout=5000)
            actual = page.evaluate("() => window.__rtcMidPathRetainedReceive()")
            assert actual == {"sameSocket": True, "sameJob": True, "oldClosed": True,
                              "recovering": True, "prefix": prefix, "saved": False}, actual
            retained.append(actual)
        # The reverse sender cannot release its remaining old bytes until the
        # old shared channel closed and both receive jobs retained their prefixes.
        assert b.evaluate("() => window.__rtcSourceHeld()")
        b.evaluate("() => window.__rtcReleaseSource()")
        verify_ordinary_download(b, a_row, a_name, a_payload)
        verify_ordinary_download(a, b_row, b_name, b_payload)
        trigger = a.evaluate("() => window.__rtcMidPathBoundaryEvidence()")
        assert all(trigger[k] for k in ("fired", "sameSocket", "newPeer", "newChannel", "oldClosed", "native")), trigger
        assert trigger["reconnects"] == 1, trigger
        final = []
        for page, name, prefix, pinned in ((a, b_name, batch, pinned_a), (b, a_name, 2 * batch, pinned_b)):
            outcome = page.evaluate("name => window.__rtcStallResult(name)", name)
            assert all(outcome[k] for k in ("sameSocket", "sameJob", "verified", "native", "saved")), outcome
            assert not outcome["samePeer"] and not outcome["sameChannel"], outcome
            assert outcome["disconnects"] == pinned["disconnects"], outcome
            assert outcome["resumedBytes"] == prefix and outcome["resumeCount"] == 1, outcome
            queue = page.evaluate("name => window.__rtcQueueEvidence([name])", name)
            assert queue["total"] == queue["verified"] == queue["unique"] == 1 and queue["remaining"] == 0, queue
            final.append(outcome)
        replacements = [page.evaluate("() => window.__rtcCurrentMidPath()") for page in (a, b)]
        assert all(after["pathAllowed"] and after["ready"] and after["attempt"] > before["attempt"]
                   for after, before in zip(replacements, initial)), replacements
        print("MIDPATH_BIDIRECTIONAL_NATIVE_SAVE", json.dumps({
            "resumeOffsetsByReceiver": [row["resumedBytes"] for row in final],
            "bothDownloadsByteAndSha256Verified": True, "retained": retained, "replacementRoutes": [
                row["activeRoute"] for row in replacements],
            "scope": "same-peer native RTC, injected negative boundary, not natural ICE reclassification",
        }), flush=True)
        return "passed"
    finally:
        # Ensure no harness hold survives an assertion/timeout.
        a.evaluate("() => window.__rtcReleaseMidPathBoundary()")
        for page in (a, b):
            page.evaluate("() => { if (window.__rtcSourceHeld()) window.__rtcReleaseSource(); }")


def ordinary_buffer_benchmark(a, b):
    """Measure 33/64/100 MiB, interleaved repeats, on one verified native channel."""
    configs = [(512, 384), (1024, 768), (2048, 1536)]
    with tempfile.TemporaryDirectory(prefix="samewave-rtc-bench-") as directory:
        for size_mib in (33, 64, 100):
            # Use real local file paths; Playwright in-memory upload payloads
            # are limited in size. No network or public service upload.
            size = size_mib * 1024 * 1024 + 19
            name = f"native-ordinary-buffer-{size_mib}MiB.bin"
            payload = b"S" * (size - 1) + b"{"
            digest = hashlib.sha256(payload).hexdigest()
            fixture = Path(directory) / name
            fixture.write_bytes(payload)
            a.locator("#send-files").set_input_files(str(fixture))
            row = b.locator("#incoming-requests .file-row").filter(has_text=name)
            receive = row.get_by_role("button", name="接收", exact=True)
            receive.wait_for(timeout=15000)
            samples = {high: [] for high, _ in configs}
            # Rotate order to reduce systematic warm-up, cache and GC effects.
            for repetition in range(3):
                for high, low in configs[repetition:] + configs[:repetition]:
                    a.wait_for_function("() => window.__rtcBenchIdle()", timeout=15000)
                    before = [page.evaluate("window.__rtcEvidence()") for page in (a, b)]
                    assert all(e["signal"] and e["peers"][0]["ready"] and
                               e["peers"][0]["verified"] and e["peers"][0]["native"] for e in before), before
                    a.evaluate("config => window.__rtcBenchConfigure(config)", [high, low])
                    b.evaluate("name => window.__rtcBenchArmReceive(name)", name)
                    started = time.monotonic_ns()
                    receive.click(timeout=15000)
                    row.locator("a.download-link").wait_for(state="visible", timeout=90000)
                    ui_observed_ms = (time.monotonic_ns() - started) / 1_000_000
                    # Use the actual app queue insertion and verified finish
                    # on the receiver, not locator polling / click latency.
                    elapsed_ms = b.evaluate("window.__rtcBenchReceiveResult()")
                    counters = a.evaluate("window.__rtcBenchResult()")
                    assert counters["bytesSent"] == size, counters
                    assert counters["framesSent"] == (size + 16383) // 16384, counters
                    assert 0 < counters["peakBufferedBytes"] <= high * 1024, counters
                    verify_ordinary_download(b, row, name, payload)
                    after = [page.evaluate("window.__rtcEvidence()") for page in (a, b)]
                    assert all(e["signal"] and e["peers"][0]["ready"] and
                               e["peers"][0]["verified"] and e["peers"][0]["native"] for e in after), after
                    sample = {
                        "highKiB": high, "lowKiB": low, "repetition": repetition + 1,
                        "sizeMiB": size_mib, "bytes": size, "sha256": digest,
                        "requestToVerifiedMs": round(elapsed_ms, 2),
                        "uiObservedMs": round(ui_observed_ms, 2),
                        "MiBps": round(size / (1024 * 1024) / (elapsed_ms / 1000), 3),
                        **counters, "routeCodes": [e["peers"][0]["route"] for e in after],
                        "scope": "same-host native ordinary app RTC; not physical LAN performance",
                    }
                    samples[high].append(sample)
                    print("ORDINARY_RTC_BUFFER_SAMPLE", json.dumps(sample), flush=True)
                    b.evaluate("name => window.__rtcBenchRelease(name)", name)
                    receive.wait_for(timeout=15000)
            print("ORDINARY_RTC_BUFFER_SUMMARY", json.dumps([
                {"sizeMiB": size_mib, "highKiB": high, "lowKiB": low,
                 "repetitions": len(samples[high]),
                 "medianMiBps": round(statistics.median(s["MiBps"] for s in samples[high]), 3),
                 "minMiBps": min(s["MiBps"] for s in samples[high]),
                 "maxMiBps": max(s["MiBps"] for s in samples[high]),
                 "peakBufferedBytes": max(s["peakBufferedBytes"] for s in samples[high]),
                 "medianBufferWaitMs": statistics.median(s["bufferWaitMs"] for s in samples[high]),
                 "totalBufferWaits": sum(s["bufferWaitCount"] for s in samples[high])}
                for high, low in configs
            ]), flush=True)
            a.wait_for_function("() => window.__rtcBenchIdle()", timeout=15000)
    # Restore the production limits after the test.
    a.evaluate("window.__rtcBenchConfigure([512,384]); window.__rtcBenchResult()")


def shield_attempt(browser):
    contexts = [browser.new_context(accept_downloads=True) for _ in range(3)]
    errors = []
    try:
        pages = []
        code = "SHD" + uuid.uuid4().hex[:11].upper()
        def enter(page):
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.goto(BASE + "/")  # ordinary entry, never QA mode
            page.locator("#room-code-input").fill(code)
            page.locator("#enter-room").click()
            try:
                page.locator("#room-screen").wait_for(state="visible", timeout=20000)
            except PlaywrightTimeout:
                print("SHIELD_ENTRY_FAILED",json.dumps({
                    "feedback":page.locator("#feedback").inner_text(),
                    "toast":page.locator("#toast-message").text_content(),
                    "signal":page.evaluate("window.__rtcEvidence().signal"),
                    "pageErrors":errors},ensure_ascii=False),flush=True)
                raise

        for index, context in enumerate(contexts):
            context.add_init_script("localStorage.setItem('lan-room-device-name', " +
                                    json.dumps("Shield Device " + "ABC"[index]) + ");")
            context.route("**/static/app.js", lambda route: inject_observation(route))
            page = context.new_page()
            enter(page)
            pages.append(page)
            if index == 1:
                pages[0].locator("#toast-message").filter(has_text="新设备已加入配对：Shield Device B").wait_for(timeout=5000)
                assert pages[0].locator("#toast").get_attribute("aria-hidden") == "true"
                assert "Shield Device B" in pages[0].locator("#peer-live-status").text_content()

        a, b, c = pages
        def native_ready(page):
            page.wait_for_function("""() => {
              try {
                const e=window.__rtcEvidence();
                return e.signal && e.peers.length===2 && e.peers.every(p=>p.native && p.ready && p.verified && p.remoteReady);
              } catch { return false; }
            }""", timeout=60000)
        for page in pages:
            native_ready(page)
        print("SHIELD_NATIVE_MESH_READY", flush=True)
        def row(page, name):
            return page.locator("#incoming-requests .file-row").filter(has_text=name)
        def share(page, name, payload):
            page.locator("#send-files").set_input_files([
                {"name":name, "mimeType":"application/octet-stream", "buffer":payload}])
        def block_button(page, label):
            return page.locator("#peer-list").get_by_role("button", name=label, exact=True)
        def verify_receive(page, name, payload, label="接收"):
            item=row(page,name)
            item.get_by_role("button", name=label, exact=True).click(timeout=20000)
            verify_ordinary_download(page,item,name,payload)
        saved_payload = b"verified before blocking"
        share(b,"shield-saved.bin",saved_payload)
        verify_receive(a,"shield-saved.bin",saved_payload)

        # One same-profile follower exercises the actual delegated action and
        # takeover; 320px viewport verifies the new compact layout.
        follower = contexts[0].new_page()
        follower.set_viewport_size({"width":320,"height":760})
        enter(follower)
        block_button(follower,"屏蔽 Shield Device B").wait_for(timeout=15000)
        bbox=block_button(follower,"屏蔽 Shield Device B").bounding_box()
        assert bbox["width"]>=44 and bbox["height"]>=44 and bbox["x"]+bbox["width"]<=320, bbox
        assert follower.evaluate("document.documentElement.scrollWidth <= innerWidth")
        held = b"blocked active receive" * 65536
        stage_gated_receive(b,a,"shield-active.bin",held,[("shield-queued.bin",b"queued before block")])
        outgoing=b"blocked outgoing receive" * 65536
        stage_gated_receive(a,b,"shield-outgoing.bin",outgoing)
        follower.locator("#peer-list").get_by_role("button", name="屏蔽 Shield Device B", exact=True).click()
        follower.locator("#action-confirm-accept").click()
        a.locator("#peer-list .device-row").filter(has_text="Shield Device B").get_by_text("已屏蔽",exact=True).wait_for()
        follower.locator("#peer-list .device-row").filter(has_text="Shield Device B").get_by_text("已屏蔽",exact=True).wait_for()
        for name in ("shield-active.bin","shield-queued.bin"):
            row(a,name).locator(".transfer-status").filter(has_text="已取消").wait_for()
        assert a.evaluate("names=>{const e=window.__rtcQueueEvidence(names);return !e.active && e.remaining===0 && e.verified===0}", ["shield-active.bin","shield-queued.bin"])
        b.evaluate("window.__rtcReleaseSource()")
        a.evaluate("window.__rtcReleaseSource()")
        for page in (a,b):
            page.wait_for_function("window.__rtcBenchIdle()",timeout=10000)
        assert b.evaluate("window.__rtcReceiveEvidence().received <= 256 * 1024")
        assert b.evaluate("window.__rtcQueueEvidence(['shield-outgoing.bin']).verified") == 0
        assert a.locator("#peer-list .device-row").count()==2
        assert "已屏蔽" in a.locator("#peer-live-status").text_content()
        # New metadata cannot cross the shield, but C can receive from both.
        pa=b"new from A"; pb=b"new from B"
        share(a,"shield-a-new.bin",pa); share(b,"shield-b-new.bin",pb)
        verify_receive(c,"shield-a-new.bin",pa)
        verify_receive(c,"shield-b-new.bin",pb)
        assert row(a,"shield-b-new.bin").count()==0
        assert row(b,"shield-a-new.bin").count()==0
        verify_ordinary_download(a,row(a,"shield-saved.bin"),"shield-saved.bin",saved_payload)
        print("SHIELD_LOCAL_ISOLATION", flush=True)

        # Authenticated refresh of the blocked member, then same-profile
        # owner closes. Neither event may silently lift the local policy.
        b.reload()
        b.locator("#enter-room").click()
        b.locator("#room-screen").wait_for(state="visible", timeout=30000)
        for page in pages:
            native_ready(page)
        a.locator("#peer-list .device-row").filter(has_text="Shield Device B").get_by_text("已屏蔽",exact=True).wait_for()
        assert "新设备已加入配对：Shield Device B" not in a.locator("#toast-message").text_content()
        assert row(b,"shield-a-new.bin").count()==0
        # Simulate a read failure of the shield policy only in the waiting
        # follower. Existing session/exit storage and real browser locking,
        # signalling and RTC path checks are unchanged.
        follower.evaluate("""() => {
          const get=Storage.prototype.getItem;
          const key='samewave-shields:' + document.querySelector('#room-code-input').value;
          const stored=JSON.parse(get.call(localStorage,key));
          if (!Array.isArray(stored?.peers) || stored.peers.length!==1)
            throw Error('expected persisted shield before takeover');
          let fail=true, misses=0;
          Storage.prototype.getItem=function(k) {
            if (fail && this===localStorage && k===key) {
              misses++;
              throw new DOMException('test shield storage read unavailable','SecurityError');
            }
            return get.call(this,k);
          };
          window.__rtcShieldStorageMisses=()=>misses;
          window.__rtcRestoreShieldStorage=()=>{fail=false;};
        }""")
        # An ordinary live receiver handoff is also a bounded recovery.
        # Hold C's real source after a verified prefix, then close the owner;
        # use the existing follower and room rather than another test member.
        handoff_name="handoff-deadline.bin"
        handoff_payload=b"H"*(3*256*1024+17)
        stage_gated_receive(c,a,handoff_name,handoff_payload)
        follower.locator("#receive-tab").click()
        row(follower,handoff_name).locator(".transfer-status").filter(has_text="传输中").wait_for(timeout=5000)
        a.close()
        c.evaluate("window.__rtcReleaseSource()")
        native_ready(follower)
        wait=follower.evaluate("name=>window.__rtcHandoffWait(name)",handoff_name)
        assert wait["owner"] and wait["recovering"] and wait["timer"] and 0<wait["remaining"]<=90000,wait
        follower.locator("#peer-list .device-status").filter(has_text="屏蔽设置待确认").first.wait_for()
        assert follower.locator("#peer-list .device-status").filter(has_text="屏蔽设置待确认").count()==2
        assert follower.evaluate("window.__rtcShieldStorageMisses()")>0
        assert follower.evaluate("window.__rtcShieldTakeoverEvidence()")=={
            "owner":True,"resumed":True,"unknown":True,"blockedCount":2}
        # Both directions fail closed while the policy cannot be read.
        # B and C still exchange normally, so a missing catalogue at A cannot
        # be explained simply by a global signalling or transport failure.
        uncertain_out=b"share during unconfirmed block settings"
        unaffected=b"unblocked C to B while A policy uncertain"
        share(follower,"shield-uncertain-out.bin",uncertain_out)
        follower.locator("#sent-files").get_by_text("shield-uncertain-out.bin",exact=True).wait_for(state="attached")
        share(c,"shield-uncertain-in.bin",unaffected)
        verify_receive(b,"shield-uncertain-in.bin",unaffected)
        assert row(b,"shield-uncertain-out.bin").count()==0
        assert row(c,"shield-uncertain-out.bin").count()==0
        assert row(follower,"shield-uncertain-in.bin").count()==0
        # Retry via actual UI: authoritative local policy restores only C.
        follower.evaluate("window.__rtcRestoreShieldStorage()")
        follower.locator("#peer-list .device-row").filter(has_text="Shield Device C").get_by_role(
            "button",name="重新读取屏蔽设置",exact=True).click()
        follower.locator("#peer-list .device-row").filter(has_text="Shield Device B").get_by_text("已屏蔽",exact=True).wait_for()
        block_button(follower,"屏蔽 Shield Device C").wait_for()
        assert follower.evaluate("window.__rtcShieldTakeoverEvidence()")=={
            "owner":True,"resumed":True,"unknown":False,"blockedCount":1}
        verify_receive(c,"shield-uncertain-out.bin",uncertain_out)
        follower.locator("#receive-tab").click()
        verify_receive(follower,"shield-uncertain-in.bin",unaffected)
        # No explicit new Receive; the same verified sender and retained
        # file handle allow automatic restart within the new owner deadline.
        verify_ordinary_download(follower,row(follower,handoff_name),handoff_name,handoff_payload)
        print("ORDINARY_HANDOFF_DEADLINE",json.dumps({
            "scope":"same-host native Chromium; actual ordinary receiver tab close",
            "boundedNewOwnerWait":True,"remainingMs":wait["remaining"],
            "originalSourceAutomaticDownloadByteAndSha256Verified":True}),flush=True)
        assert row(b,"shield-uncertain-out.bin").count()==0
        verify_ordinary_download(follower,row(follower,"shield-saved.bin"),"shield-saved.bin",saved_payload)
        print("SHIELD_TAKEOVER_STORAGE_RTC_RESULT", json.dumps({
            "scope":"same-host-native-chromium-normal-entry",
            "failedReadObserved":True,"allFileExchangeClosed":True,
            "unaffectedPeerDownload":True,"restoredUnblockedPeerOnly":True,
            "independentDownloadsByteAndSha256Verified":4,"priorCopyRetained":True}), flush=True)
        # Foreground mobile peer UI in English, including the action and status.
        follower.locator("#room-language").click()
        block_button(follower,"Unblock Shield Device B").wait_for()
        assert "Blocked" in follower.locator("#peer-live-status").text_content()
        assert follower.evaluate("document.documentElement.scrollWidth <= innerWidth")
        follower.locator("#share-tab").click()
        share(follower,"shield-owner-fresh.bin",b"fresh after owner takeover")
        verify_receive(c,"shield-owner-fresh.bin",b"fresh after owner takeover")
        assert row(b,"shield-owner-fresh.bin").count()==0
        assert row(b,"shield-a-new.bin").count()==0
        new_payload=b"fresh after authenticated reconnect"
        share(b,"shield-resumed.bin",new_payload)
        verify_receive(c,"shield-resumed.bin",new_payload)
        assert row(follower,"shield-resumed.bin").count()==0
        follower.locator("#receive-tab").click()
        verify_ordinary_download(follower,row(follower,"shield-saved.bin"),"shield-saved.bin",saved_payload)
        block_button(follower,"Unblock Shield Device B").click()
        block_button(follower,"Block Shield Device B").wait_for(timeout=20000)
        row(follower,"shield-resumed.bin").wait_for(timeout=20000)
        assert follower.evaluate("names=>{const e=window.__rtcQueueEvidence(names);return !e.active && e.remaining===0 && e.verified===0}", ["shield-active.bin","shield-queued.bin"])
        verify_receive(follower,"shield-resumed.bin",new_payload,label="Receive")
        assert not errors,errors
        print("PASS: native ordinary 3-peer local block, both held send/receive halted and queue revoked, verified saves retained, three unaffected peer downloads, reconnect and mirrored takeover, safe unblocking", flush=True)
    finally:
        for context in contexts:
            context.close()


def app_attempt(browser, *, midpath=None):
    contexts = [browser.new_context(accept_downloads=True) for _ in range(2)]
    pages = []
    errors = []
    try:
        def observation_handler(previous_release):
            return lambda route: inject_observation(
                route, boundary=midpath in (midpath_boundary_attempt, midpath_bidirectional_attempt),
                previous_release=previous_release)
        for index, context in enumerate(contexts):
            context.route("**/static/app.js", observation_handler(midpath is mixed_ordinary_attempt and index==0))
            page = context.new_page()
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.goto(BASE + ("/" if midpath in (unanswered_drain_attempt, interrupted_batch_attempt,
                                                   cancellation_retry_attempt, withdrawal_queue_attempt,
                                                    withdrawal_replacement_attempt, mixed_ordinary_attempt, source_confirmation_attempt) else "/?qa=1"))
            page.wait_for_function("typeof window.__rtcEvidence === 'function'")
            pages.append(page)
        a, b = pages
        code = "RTC" + uuid.uuid4().hex[:10].upper()
        for page in pages:
            page.locator("#room-code-input").fill(code)
            page.locator("#enter-room").click()
            try:
                page.locator("#room-screen").wait_for(state="visible", timeout=15000)
            except PlaywrightTimeout as exc:
                print("APP_RTC_ENTRY_FAILED", json.dumps({
                    "feedback": page.locator("#feedback").inner_text(),
                    "state": page.evaluate("window.__rtcEvidence()"),
                    "pageErrors": errors,
                }, ensure_ascii=False))
                raise AssertionError("actual application did not enter test room") from exc
        for page in pages:
            page.wait_for_function("window.__rtcEvidence().peers.length===1")
        deadline = time.monotonic() + 45
        while True:
            evidence = [page.evaluate("window.__rtcEvidence()") for page in pages]
            if all(row["peers"][0]["ready"] for row in evidence):
                break
            if time.monotonic() >= deadline:
                assert all(row["signal"] and not row["jobs"] for row in evidence), evidence
                assert not errors, errors
                print("APP_RTC_BLOCKED", json.dumps(evidence, ensure_ascii=False))
                if midpath:
                    marker = {
                        midpath_boundary_attempt: "MIDPATH_BOUNDARY_RTC_STAGE",
                        midpath_bidirectional_attempt: "MIDPATH_BIDIRECTIONAL_RTC_STAGE",
                    }.get(midpath, "MIDPATH_RTC_STAGE")
                    print(marker, json.dumps({"stage": "peers-not-ready", "endpoints": [
                        page.evaluate("() => window.__rtcCurrentMidPath()") for page in pages]}), flush=True)
                print("BLOCKED: actual same-host application path did not become ready; no production policy override and no payload claim")
                return "blocked"
            a.wait_for_timeout(200)
        assert all(row["peers"][0]["native"] and row["peers"][0]["verified"] and
                   row["peers"][0]["remoteReady"] for row in evidence), evidence
        print("APP_RTC_READY", json.dumps(evidence, ensure_ascii=False))
        if midpath:
            outcome = midpath(a, b)
            assert not errors, errors
            return outcome
        payload = b"S" * (8 * 1024 * 1024 + 18) + b"{"
        expected = hashlib.sha256(payload).hexdigest()
        a.locator("#send-files").set_input_files([
            {"name": "native-stream.bin", "mimeType": "application/octet-stream", "buffer": payload},
            {"name": "native-normal.txt", "mimeType": "text/plain", "buffer": b"native normal"},
        ])
        b.evaluate("window.__rtcPickerFixture()")
        b.locator("#incoming-requests").get_by_text("native-stream.bin", exact=True).wait_for()
        stream_row = b.locator("#incoming-requests .file-row").filter(has_text="native-stream.bin")
        stream_row.get_by_role("button", name="检测流式支持", exact=True).click()
        stream_row.get_by_role("button", name="接收并保存（测试）", exact=True).click()
        stream_row.locator(".transfer-status.saved").filter(has_text="已保存").wait_for(timeout=90000)
        result = b.evaluate("window.__rtcSaved()")
        assert result["saved"] and result["bytes"] == len(payload) and result["digest"] == expected, result
        assert result["url"] is None and result["metrics"]["peakPendingBytes"] <= 512 * 1024, result
        b.evaluate("window.__rtcRemove()")
        normal = b.locator("#incoming-requests .file-row").filter(has_text="native-normal.txt")
        normal.get_by_role("button", name="接收", exact=True).click()
        link = normal.locator("a.download-link")
        with b.expect_download(timeout=30000) as info:
            link.click(timeout=30000)
        assert Path(info.value.path()).read_bytes() == b"native normal"
        heartbeat_fault_attempt(a, b)
        signal_close_attempt(a, b)
        receive_stall_attempt(a, b)
        unanswered_drain_attempt(a, b)
        ordinary_buffer_benchmark(a, b)
        assert not errors, errors
        print("PASS: actual app signalling, verified native RTC, streamed OPFS commit and normal download", json.dumps(result))
        return "passed"
    finally:
        for context in contexts:
            context.close()


with sync_playwright() as p:
    binary = os.getenv("CHROMIUM_BINARY")
    browser = p.chromium.launch(headless=True, **({"executable_path": binary} if binary else {}))
    if os.getenv("SAMEWAVE_SOURCE_CONFIRMATION_ONLY"):
        result = app_attempt(browser, midpath=source_confirmation_attempt)
        print("ORDINARY_SOURCE_CONFIRMATION_RESULT", result, flush=True)
        browser.close()
        assert result == "passed", "source confirmation acceptance requires a verified native channel"
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_LOCAL_SHIELD_ONLY"):
        shield_attempt(browser)
        browser.close()
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_ORDINARY_CANCEL_WITHDRAW_ONLY"):
        cancel_result = app_attempt(browser, midpath=cancellation_retry_attempt)
        print("ORDINARY_CANCEL_RETRY_RTC_RESULT", cancel_result, flush=True)
        assert cancel_result == "passed", "cancel/retry acceptance requires a verified native channel"
        withdraw_result = app_attempt(browser, midpath=withdrawal_queue_attempt)
        print("ORDINARY_WITHDRAW_QUEUE_RTC_RESULT", withdraw_result, flush=True)
        assert withdraw_result == "passed", "withdrawal acceptance requires a verified native channel"
        browser.close()
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_MIXED_ORDINARY_ONLY"):
        result = app_attempt(browser, midpath=mixed_ordinary_attempt)
        print("MIXED_ORDINARY_RTC_RESULT", result, flush=True)
        browser.close()
        assert result == "passed", "mixed-release acceptance requires a verified native channel"
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_ORDINARY_WITHDRAW_REPLACEMENT_ONLY"):
        result = app_attempt(browser, midpath=withdrawal_replacement_attempt)
        print("ORDINARY_WITHDRAW_REPLACEMENT_RTC_RESULT", result, flush=True)
        browser.close()
        assert result == "passed", "withdrawal replacement acceptance requires a verified native channel"
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_ORDINARY_DOUBLE_SOCKET_ONLY"):
        result = app_attempt(browser, midpath=interrupted_batch_attempt)
        print("ORDINARY_DOUBLE_SOCKET_RTC_RESULT", result, flush=True)
        browser.close()
        assert result == "passed", "double-close acceptance requires a strictly verified native channel"
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_ORDINARY_DRAIN_REPLACEMENT_ONLY"):
        result = app_attempt(browser, midpath=unanswered_drain_attempt)
        print("ORDINARY_DRAIN_REPLACEMENT_RTC_RESULT", result, flush=True)
        browser.close()
        assert result == "passed", "six-file ordinary drain acceptance requires a strictly verified native channel"
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_ORDINARY_SEGMENTED_RESUME_ONLY"):
        result = app_attempt(browser, midpath=signal_close_attempt)
        print("ORDINARY_SEGMENTED_RESUME_RTC_RESULT", result, flush=True)
        browser.close()
        assert result == "passed", "no strictly verified native ordinary resume observed"
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_MIDPATH_BIDIRECTIONAL_ONLY"):
        print("MIDPATH_BIDIRECTIONAL_RTC_RESULT", app_attempt(browser, midpath=midpath_bidirectional_attempt), flush=True)
        browser.close()
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_MIDPATH_BOUNDARY_ONLY"):
        print("MIDPATH_BOUNDARY_RTC_RESULT", app_attempt(browser, midpath=midpath_boundary_attempt), flush=True)
        browser.close()
        raise SystemExit(0)
    if os.getenv("SAMEWAVE_MIDPATH_ONLY"):
        print("MIDPATH_RTC_RESULT", app_attempt(browser, midpath=midpath_recovery_attempt), flush=True)
        browser.close()
        raise SystemExit(0)
    context = browser.new_context()
    page = context.new_page()
    page.goto(BASE)
    result = page.evaluate(DATA_PLANE, {"size": SIZE, "expected": EXPECTED})
    assert result["bytes"] == result["written"] == SIZE and result["digest"] == EXPECTED, result
    assert result["frames"] == (SIZE + 16383) // 16384 and result["peakPending"] <= 512 * 1024, result
    assert result["native"] and result["ordered"], result
    print("NATIVE_RTC_BASELINE", json.dumps(result))
    print("PASS: native Chromium RTCDataChannel transfers actual framed bytes to verified OPFS file")
    context.close()
    # This case adds a fresh member after two initial entries. Run it before
    # the late rapid recovery/mixed-version cases consume the local service's
    # rolling 15-enter budget. Do not relax application/server limits.
    source_result = app_attempt(browser, midpath=source_confirmation_attempt)
    print("ORDINARY_SOURCE_CONFIRMATION_RESULT", source_result, flush=True)
    assert source_result == "passed", "source confirmation acceptance requires a verified native channel"
    print("MIDPATH_BOUNDARY_RTC_RESULT", app_attempt(browser, midpath=midpath_boundary_attempt), flush=True)
    print("MIDPATH_BIDIRECTIONAL_RTC_RESULT", app_attempt(browser, midpath=midpath_bidirectional_attempt), flush=True)
    print("MIDPATH_RTC_RESULT", app_attempt(browser, midpath=midpath_recovery_attempt), flush=True)
    print("APP_RTC_RESULT", app_attempt(browser))
    double_socket_result = app_attempt(browser, midpath=interrupted_batch_attempt)
    print("ORDINARY_DOUBLE_SOCKET_RTC_RESULT", double_socket_result, flush=True)
    assert double_socket_result == "passed", "double-close acceptance requires a strictly verified native channel"
    cancel_result = app_attempt(browser, midpath=cancellation_retry_attempt)
    print("ORDINARY_CANCEL_RETRY_RTC_RESULT", cancel_result, flush=True)
    assert cancel_result == "passed", "cancel/retry acceptance requires a verified native channel"
    withdraw_result = app_attempt(browser, midpath=withdrawal_queue_attempt)
    print("ORDINARY_WITHDRAW_QUEUE_RTC_RESULT", withdraw_result, flush=True)
    assert withdraw_result == "passed", "withdrawal acceptance requires a verified native channel"
    replacement_result = app_attempt(browser, midpath=withdrawal_replacement_attempt)
    print("ORDINARY_WITHDRAW_REPLACEMENT_RTC_RESULT", replacement_result, flush=True)
    assert replacement_result == "passed", "withdrawal replacement acceptance requires a verified native channel"
    mixed_result = app_attempt(browser, midpath=mixed_ordinary_attempt)
    print("MIXED_ORDINARY_RTC_RESULT", mixed_result, flush=True)
    assert mixed_result == "passed", "mixed-release acceptance requires a verified native channel"
    browser.close()
