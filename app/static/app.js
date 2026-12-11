const $=id=>document.getElementById(id),story=$('story'),generate=$('generate'),player=$('player'),download=$('download');
story.addEventListener('input',()=> $('count').textContent=story.value.length.toLocaleString()+' / 12,000');
let timer=null;
async function loadQuota(){try{const r=await fetch('/api/quota');const q=await r.json();$('quota-label').textContent=q.remaining_today+' of '+q.daily_limit+' left today (UTC reset)'}catch{$('quota-label').textContent='daily limit applies'}}
function progress(job){
 $('stage').textContent=job.stage||'Working…';$('percent').textContent=(job.progress||0)+'%';$('bar').style.width=(job.progress||0)+'%';
 const steps=[...document.querySelectorAll('.step')],p=job.progress||0;
 steps[0].className='step '+(p>=3?'done':'');steps[1].className='step '+(p>=8&&p<84?'active':p>=84?'done':'');steps[2].className='step '+(p>=84&&p<100?'active':p>=100?'done':'');
 if(job.total_scenes)$('scene-detail').textContent=job.total_scenes+' sequential visual clips';
 if(job.scenes?.length)$('notice').textContent=job.scenes.map(s=>'Scene '+s.index+': '+s.status).join(' · ');
 if(job.status==='done'){clearInterval(timer);generate.disabled=false;player.hidden=false;$('empty').hidden=true;player.src=job.video_url+'?v='+Date.now();download.href=job.video_url;download.hidden=false;$('notice').textContent='Completed · '+job.duration+' seconds · MP4 ready to download.';loadQuota()}
 if(job.status==='error'){clearInterval(timer);generate.disabled=false;$('notice').textContent='Generation failed: '+job.message;loadQuota()}
}
async function poll(id){try{const r=await fetch('/api/jobs/'+id);if(!r.ok)throw Error('Could not read job status');const job=await r.json();progress(job);if(job.status==='done'||job.status==='error')return}catch(e){$('notice').textContent=e.message;clearInterval(timer);generate.disabled=false}}
generate.addEventListener('click',async()=>{
 const text=story.value.trim();if(text.length<10){$('notice').textContent='Please enter at least 10 characters of story text.';story.focus();return}
 generate.disabled=true;download.hidden=true;player.hidden=true;$('empty').hidden=false;player.removeAttribute('src');$('notice').textContent='Starting your video…';$('stage').textContent='Starting…';$('percent').textContent='0%';$('bar').style.width='0%';document.querySelectorAll('.step').forEach(s=>s.className='step');
 try{const r=await fetch('/api/generate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({story:text,style:$('style').value,aspect_ratio:$('ratio').value,duration:Number($('duration').value)})});const data=await r.json();if(!r.ok){const detail=data.detail;if(typeof detail==='object'&&detail){if(detail.quota)$('quota-label').textContent=detail.quota.remaining_today+' of '+detail.quota.daily_limit+' left today';throw Error(detail.message||'Request rejected')}throw Error(detail||'Could not start generation')}if(data.quota)$('quota-label').textContent=data.quota.remaining_today+' of '+data.quota.daily_limit+' left today';$('notice').textContent=data.message||'Request accepted.';await poll(data.job_id);timer=setInterval(()=>poll(data.job_id),1200)}catch(e){generate.disabled=false;$('notice').textContent=e.message;loadQuota()}
});
loadQuota();