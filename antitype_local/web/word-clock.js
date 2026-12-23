// Estimate word onsets from the *actual decoded audio*, without another model.
// The result is not forced alignment: word durations are weighted estimates.
(function(root){
  function wordCues(text,samples,rate){
    const words=Array.from(text.matchAll(/\S+/gu),m=>({
      end:m.index+m[0].length,
      weight:Math.max(.2,Math.pow((m[0].match(/[\p{L}\p{N}]/gu)||[]).length,.75))
    }));
    if(!words.length||!samples?.length||!Number.isFinite(rate)||rate<=0)return [];
    const hop=Math.max(1,Math.round(rate*.01)),frames=[];
    let peak=0;
    for(let i=0;i<samples.length;i+=hop){
      let sum=0,n=0;
      for(let j=i;j<Math.min(i+hop,samples.length);j+=4){const v=samples[j];if(Number.isFinite(v)){sum+=v*v;n++;}}
      const rms=n?Math.sqrt(sum/n):0;
      frames.push(rms);peak=Math.max(peak,rms);
    }
    const threshold=Math.max(.0001,peak*.04);
    let first=frames.findIndex(v=>v>=threshold),last=frames.length-1;
    if(first<0){first=0;last=frames.length-1;}
    else while(last>first&&frames[last]<threshold)last--;
    // Treat each active frame as one unit of speaking time; quiet gaps do not
    // advance the word clock. This tracks pauses without relying on token arrival.
    const voiced=[];
    for(let i=first;i<=last;i++)if(frames[i]>=threshold||peak<threshold)voiced.push(i);
    const total=words.reduce((sum,w)=>sum+w.weight,0);
    let elapsed=0;
    return words.map(word=>{
      const frame=voiced[Math.min(voiced.length-1,Math.floor(elapsed/total*voiced.length))]??first;
      elapsed+=word.weight;
      return {at:frame*hop/rate,end:word.end};
    });
  }
  const api={wordCues};
  if(typeof module==='object'&&module.exports)module.exports=api;
  if(root)root.wordClock=api;
})(typeof window!=='undefined'?window:null);
