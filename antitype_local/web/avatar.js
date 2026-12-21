/* Original procedural 3D avatar. No weights, images, CDN, or network access. */
(() => {
  const canvas = document.querySelector('#avatar');
  const fallback = document.querySelector('#avatar-fallback');
  let level = 0;
  window.localAvatar = { setMouth(value) { level = Math.max(0, Math.min(1, Number(value) || 0)); } };
  const gl = canvas.getContext('webgl', {alpha:true, antialias:true});
  if (!gl) { canvas.hidden = true; fallback.hidden = false; window.localAvatar.setMouth = value => fallback.style.setProperty('--mouth', String(.35+value*2)); return; }
  function shader(type, source) {
    const s = gl.createShader(type); gl.shaderSource(s, source); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s;
  }
  try {
    const vs = shader(gl.VERTEX_SHADER, `attribute vec3 a; uniform vec3 pos, scale; uniform float yaw, aspect, bounce; varying vec3 normal;
      void main(){float c=cos(yaw),s=sin(yaw);mat3 rotation=mat3(c,0.,-s,0.,1.,0.,s,0.,c);vec3 p=rotation*(a*scale+pos);p.y+=bounce;normal=normalize(rotation*(a/scale));float z=5.2-p.z;gl_Position=vec4(p.x*2.9/aspect,p.y*2.9,z-1.5,z);}`);
    const fs = shader(gl.FRAGMENT_SHADER, `precision mediump float;uniform vec3 paint;uniform float glow;varying vec3 normal;
      void main(){vec3 n=normalize(normal);float diffuse=max(0.,dot(n,normalize(vec3(-.55,.9,1.))));float rim=pow(1.-max(n.z,0.),2.0);vec3 color=paint*(.38+diffuse*.73)+vec3(.15,.30,.36)*rim*.55+paint*glow;gl_FragColor=vec4(color,1.);}`);
    const program = gl.createProgram();gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);
    if (!gl.getProgramParameter(program,gl.LINK_STATUS)) throw new Error('Avatar shader link failed');gl.useProgram(program);
    const verts=[], idx=[], rows=24, cols=32;
    for(let j=0;j<=rows;j++){const t=j*Math.PI/rows;for(let i=0;i<=cols;i++){const p=i*2*Math.PI/cols;verts.push(Math.sin(t)*Math.cos(p),Math.cos(t),Math.sin(t)*Math.sin(p));}}
    for(let j=0;j<rows;j++){for(let i=0;i<cols;i++){const a=j*(cols+1)+i,b=a+cols+1;idx.push(a,b,a+1,b,b+1,a+1);}}
    const vb=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,vb);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(verts),gl.STATIC_DRAW);const attr=gl.getAttribLocation(program,'a');gl.enableVertexAttribArray(attr);gl.vertexAttribPointer(attr,3,gl.FLOAT,false,0,0);
    const ib=gl.createBuffer();gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,ib);gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,new Uint16Array(idx),gl.STATIC_DRAW);
    const u={};for(const key of ['pos','scale','yaw','aspect','bounce','paint','glow'])u[key]=gl.getUniformLocation(program,key);
    gl.enable(gl.DEPTH_TEST);gl.depthFunc(gl.LEQUAL);gl.clearColor(0,0,0,0);
    function sphere(pos,scale,paint,glow=0){gl.uniform3fv(u.pos,pos);gl.uniform3fv(u.scale,scale);gl.uniform3fv(u.paint,paint);gl.uniform1f(u.glow,glow);gl.drawElements(gl.TRIANGLES,idx.length,gl.UNSIGNED_SHORT,0);}
    let last=0,mouth=0;
    function frame(now){requestAnimationFrame(frame);if(now-last<32||document.hidden)return;last=now;const dpr=Math.min(devicePixelRatio||1,1.5);const w=Math.max(1,Math.floor(canvas.clientWidth*dpr)),h=Math.max(1,Math.floor(canvas.clientHeight*dpr));if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;gl.viewport(0,0,w,h);}
      gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);gl.uniform1f(u.aspect,w/h);gl.uniform1f(u.yaw,Math.sin(now*.0007)*.16);gl.uniform1f(u.bounce,Math.sin(now*.0014)*.035);mouth+=(level-mouth)*.40;
      sphere([0,-.99,-.12],[.91,.43,.49],[.24,.36,.44]);sphere([0,-.54,0],[.26,.31,.26],[.44,.60,.67]);
      sphere([0,.25,0],[.73,.91,.68],[.55,.73,.77]);sphere([0,.24,.43],[.61,.68,.33],[.065,.15,.20]);
      sphere([-.73,.24,0],[.115,.23,.21],[.34,.52,.61]);sphere([.73,.24,0],[.115,.23,.21],[.34,.52,.61]);
      const blink=now%4900<160?.15:1;
      for(const x of [-.23,.23]){sphere([x,.39,.714],[.13,.077*blink,.045],[.20,.90,.83],.8);sphere([x+.012,.401,.746],[.026,.022*blink,.014],[.8,1.,1.],.3);}
      sphere([0,.045,.748],[.16,.022+.11*mouth,.028],[.13,.78,.71],.55);
      sphere([0,-.92,.35],[.085,.085,.045],[.18,.83,.75],.3);
    }requestAnimationFrame(frame);
  } catch(err) { console.warn('Avatar WebGL unavailable; using CSS fallback.');canvas.hidden=true;fallback.hidden=false;window.localAvatar.setMouth=value=>fallback.style.setProperty('--mouth',String(.35+value*2)); }
})();
