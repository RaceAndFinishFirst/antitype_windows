/* Numeric, page-local diagnostics. Never store prompts, recordings, routes, tokens or IDs. */
(function(root){
  'use strict';
  const LIMIT=12;
  const ms=value=>Number.isFinite(value)&&value>=0?Math.round(value):null;
  const seconds=value=>ms(value)===null?'—':(value/1000).toFixed(2)+' s';
  function sample(timing,input,playback){
    if(!timing||ms(timing.total_ms)===null)return null;
    return {input:input==='voice'?'voice':'text',stt:ms(timing.stt_ms),firstText:ms(timing.first_text_ms),firstAudio:ms(timing.first_audio_ms),
      playback:ms(playback),total:ms(timing.total_ms)};
  }
  function median(values){
    const sorted=values.filter(v=>ms(v)!==null).sort((a,b)=>a-b);
    if(!sorted.length)return null;
    const middle=Math.floor(sorted.length/2);
    return sorted.length%2?sorted[middle]:(sorted[middle-1]+sorted[middle])/2;
  }
  function report(rows){
    return ['Antitype timing report (this tab; milliseconds; playback estimated)',
      'Input,STT,First text,First audio,Playback,Total host',
      ...rows.map(r=>[r.input,r.stt,r.firstText,r.firstAudio,r.playback,r.total].map(v=>v??'').join(','))].join('\n');
  }
  const lib={LIMIT,sample,median,report,seconds};
  if(typeof module!=='undefined'&&module.exports){module.exports=lib;return;}
  const $=id=>document.getElementById(id),dialog=$('diagnostics');
  if(!dialog)return;
  let rows=[],data=null,config=null;
  const write=(id,value)=>{$('diagnostics-'+id).textContent=value;};
  function resource(key,obj){
    const valid=obj&&Number.isFinite(obj.used_mib)&&Number.isFinite(obj.total_mib)&&obj.total_mib>0&&obj.used_mib>=0&&obj.used_mib<=obj.total_mib;
    const bar=$('diagnostics-'+key+'-bar');bar.hidden=!valid;
    if(valid)bar.value=100*obj.used_mib/obj.total_mib;
    write(key,valid?(obj.used_mib/1024).toFixed(2)+' / '+(obj.total_mib/1024).toFixed(2)+' GiB':'Unavailable');
  }
  function renderHost(){
    write('status',data?'Host telemetry received · no cloud reporting':'Host telemetry unavailable / waiting');
    resource('vram',data?.gpu);resource('ram',data?.ram);
    write('gpu',Number.isFinite(data?.gpu?.utilization_pct)?data.gpu.utilization_pct+'%':'Unavailable');
    const model=data?.model,preload=data?.preload;
    write('residency',model?.state==='loaded'?'Loaded'+(Number.isFinite(model.vram_bytes)?' · '+(model.vram_bytes/1073741824).toFixed(2)+' GiB VRAM':''):model?.state==='not_loaded'?'Not loaded':'Unavailable');
    write('preload',({loading:'Loading',ready:'Completed',failed:'Failed',skipped:'Skipped',disabled:'Disabled'})[preload?.state]||'Unavailable');
    write('brain',config?.model||'Unavailable');
    write('voice',({system:'Windows voice',kokoro:'Kokoro',qwen:'Qwen clone',flite:'Flite',off:'Text only'})[config?.voice]||'Unavailable');
    write('face',config?config.face?'TalkingHead':'Robot':'Unavailable');
    write('recognition',config?config.preview_provider==='sherpa'?'Whisper + Sherpa':'Whisper Small':'Unavailable');
  }
  function renderRows(){
    const recent=rows[rows.length-1],voices=rows.map(r=>r.playback).filter(v=>v!==null);
    write('median',seconds(median(voices)));write('count',voices.length+' voice '+(voices.length===1?'reply':'replies'));
    write('latest',seconds(recent?.playback??recent?.firstText));
    write('latest-kind',recent?recent.playback!==null?'Estimated playback':'First text (host)':'No completed turns');
    const table=$('diagnostics-turns');table.replaceChildren();
    for(const row of [...rows].reverse()){
      const tr=document.createElement('tr');
      for(const value of [row.input,seconds(row.stt),seconds(row.firstText),seconds(row.firstAudio),seconds(row.playback),seconds(row.total)]){
        const td=document.createElement('td');td.textContent=value;tr.append(td);
      }table.append(tr);
    }
    $('diagnostics-empty').hidden=!!rows.length;$('diagnostics-copy').disabled=!rows.length;$('diagnostics-clear').disabled=!rows.length;
  }
  root.localDiagnostics={
    isOpen:()=>dialog.open,
    telemetry:value=>{data=value;if(dialog.open)renderHost();},
    configure:value=>{config=value;if(dialog.open)renderHost();},
    record:(timing,input,playback)=>{const row=sample(timing,input,playback);if(row){rows.push(row);rows=rows.slice(-LIMIT);if(dialog.open)renderRows();}}
  };
  $('diagnostics-open').addEventListener('click',()=>{if(!dialog.open){renderHost();renderRows();dialog.showModal();}});
  $('diagnostics-close').addEventListener('click',()=>dialog.close());
  $('diagnostics-clear').addEventListener('click',()=>{rows=[];renderRows();write('report-status','Measurements cleared.');});
  $('diagnostics-copy').addEventListener('click',async()=>{
    try{await navigator.clipboard.writeText(report(rows));write('report-status','Timing-only report copied.');}
    catch{write('report-status','Clipboard unavailable in this browser. You can still read the table.');}
  });
})(typeof window==='undefined'?globalThis:window);
