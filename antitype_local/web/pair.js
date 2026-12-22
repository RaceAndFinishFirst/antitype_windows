(() => {
  const form=document.getElementById('pair'),code=document.getElementById('code'),problem=document.getElementById('problem');
  const button=form.querySelector('button');
  form.addEventListener('submit',async event=>{
    event.preventDefault();button.disabled=true;problem.hidden=true;
    try{
      const response=await fetch('/api/pair',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:code.value})});
      const data=await response.json();
      if(!response.ok)throw new Error(data.error);
      location.reload();
    }catch(err){problem.textContent=err.message||'Could not reach your PC.';problem.hidden=false;button.disabled=false;}
  });
})();
