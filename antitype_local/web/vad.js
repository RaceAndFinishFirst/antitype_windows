/* Voice activity detection for hands-free mode: finds where speech starts and
 * ends from loudness alone, against a noise floor it keeps learning.
 * No model, no network, and no audio is kept here.
 */
(() => {
  const FRAME_MS=20;
  class SpeechDetector {
    constructor(rate,{endSilenceMs=700,startMs=120,bargeInMs=300,minLevel=.008,startRatio=3,bargeInRatio=5}={}){
      this.frameSize=Math.round(rate*FRAME_MS/1000);
      this.endFrames=Math.ceil(endSilenceMs/FRAME_MS);
      this.startFrames=Math.ceil(startMs/FRAME_MS);
      this.bargeInFrames=Math.ceil(bargeInMs/FRAME_MS);
      Object.assign(this,{minLevel,startRatio,bargeInRatio});
      this.noise=.003;this.sum=0;this.count=0;this.reset();
    }
    reset(){this.speaking=false;this.voiced=0;this.silent=0;this.quietest=1;}
    // The sound never paused, so it is probably the room: learn it as noise.
    giveUp(){this.noise=Math.max(this.noise,this.quietest);this.reset();}
    // replyPlaying asks for louder, longer speech, so that the reply leaking
    // from the speakers into the microphone does not interrupt itself.
    push(samples,replyPlaying=false){
      let event=null;
      for(const sample of samples){
        this.sum+=sample*sample;
        if(++this.count<this.frameSize)continue;
        const level=Math.sqrt(this.sum/this.count);this.sum=0;this.count=0;
        event=this.frame(level,replyPlaying)||event;
      }
      return event;
    }
    frame(level,replyPlaying){
      const ratio=replyPlaying&&!this.speaking?this.bargeInRatio:this.startRatio;
      const threshold=Math.max(this.minLevel,this.noise*ratio);
      // Once speaking, quieter sounds still count, so soft word endings are kept.
      const loud=level>(this.speaking?threshold*.6:threshold);
      if(!this.speaking){
        // Follow a quieter room quickly and a louder one slowly.
        this.noise+=(level-this.noise)*(level<this.noise?.2:loud?.003:.03);
        this.voiced=loud?this.voiced+1:Math.max(0,this.voiced-2);
        if(this.voiced>=(replyPlaying?this.bargeInFrames:this.startFrames)){
          this.speaking=true;this.silent=0;this.voiced=0;return 'start';
        }
        return null;
      }
      this.quietest=Math.min(this.quietest,level);
      this.silent=loud?0:this.silent+1;
      if(this.silent>=this.endFrames){this.reset();return 'end';}
      return null;
    }
  }
  window.SpeechDetector=SpeechDetector;
})();
