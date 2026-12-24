"use client";
import {useState,useEffect} from "react";
import {trainingRequest,type TrainingLesson} from "@/lib/staff-training";
type State={revision:string;acknowledged:boolean;passed:boolean;questions?:{id:string;prompt:string;options?:string[]}[];feedback?:string};
export default function StaffVideoPrelesson({lesson,video,onReady}:{lesson:TrainingLesson;video:{revision:string};onReady:()=>void}){
  const [state,setState]=useState<State|null>(null),[ended,setEnded]=useState(false),[answers,setAnswers]=useState<Record<string,string>>({}),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const query="?lesson_id="+encodeURIComponent(lesson.id)+"&rev="+encodeURIComponent(video.revision);
  useEffect(()=>{let active=true;trainingRequest<State>("prelesson"+query).then(x=>{if(active)setState(x);}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[query]);
  async function send(action:"acknowledge"|"check"){
    setBusy(true);setError("");
    try{setState(await trainingRequest<State>("prelesson",{lesson_id:lesson.id,revision:video.revision,action,answers:action==="check"?[answers["0"]||"",answers["1"]||""]:[]}));}
    catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  return <section className="tr-panel" aria-label="Staff video pre-lesson">
    <p className="tr-eyebrow">Watch → Questions → Practice → Feedback</p><h3>{lesson.title}</h3>
    <video controls playsInline preload="metadata" style={{width:"100%",maxHeight:"45vh"}} src={"/api/training/video"+query} onEnded={()=>setEnded(true)} onError={()=>setError("Approved video unavailable. Ask your trainer.")} aria-label={lesson.title+" demonstration"}/>
    <p className="tr-small">Sample demonstration. Your acknowledgement records your declaration, not proof of attention.</p>
    {error&&<p role="alert">{error}</p>}
    {state&&!state.acknowledged&&<button className="tr-primary" disabled={busy||!ended} onClick={()=>send("acknowledge")}>I finished watching</button>}
    {state?.acknowledged&&!state.passed&&<div className="tr-form"><h3>Check understanding</h3>{state.questions?.map(q=><label key={q.id}>{q.prompt}{q.options?<select value={answers[q.id]||""} onChange={e=>setAnswers({...answers,[q.id]:e.target.value})}><option value="">Choose an answer</option>{q.options.map(o=><option key={o}>{o}</option>)}</select>:<input value={answers[q.id]||""} onChange={e=>setAnswers({...answers,[q.id]:e.target.value})}/>}</label>)}<button className="tr-primary" disabled={busy||!answers["0"]?.trim()||!answers["1"]?.trim()} onClick={()=>send("check")}>Check both answers</button><p role="status">{state.feedback}</p></div>}
    {state?.passed&&<><p role="status">Knowledge check passed.</p><p>{lesson.brief}</p><button className="tr-primary" onClick={onReady}>Start practical exercise</button></>}
  </section>;
}
