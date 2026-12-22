class LocalRecorder extends AudioWorkletProcessor {
  constructor(){super();this.buffer=new Float32Array(2048);this.offset=0;this.active=true;this.port.onmessage=e=>{if(e.data==='stop'){if(this.offset){this.port.postMessage(this.buffer.slice(0,this.offset));this.offset=0;}this.active=false;this.port.postMessage('done');}};}
  process(inputs,outputs){const input=inputs[0]?.[0];if(this.active&&input){for(let i=0;i<input.length;i++){this.buffer[this.offset++]=input[i];if(this.offset===this.buffer.length){this.port.postMessage(this.buffer);this.buffer=new Float32Array(2048);this.offset=0;}}}for(const output of outputs)for(const channel of output)channel.fill(0);return true;}
}
registerProcessor('local-recorder',LocalRecorder);
