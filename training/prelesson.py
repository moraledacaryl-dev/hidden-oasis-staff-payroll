"""Local approved-video declaration + two server-scored questions.

This records a learner declaration, not attention or verified viewing.
A new course/version, learner role, or video hash requires a fresh check.
"""
from fastapi import HTTPException
from fastapi.responses import FileResponse
from training.media import MediaCatalogue
from training.catalogue import VERSION
import re


class Prelesson:
    def __init__(self, root, lessons, connect):
        self.media=MediaCatalogue(root,lessons)
        self.lessons=lessons
        self.connect=connect
        with connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS video_prelessons (
                learner_id TEXT NOT NULL, role TEXT NOT NULL, lesson_id TEXT NOT NULL,
                version TEXT NOT NULL, revision TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0,
                passed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(learner_id,role,lesson_id,version,revision))""")

    def videos(self):
        return {key:{'revision':value['revision']} for key,value in self.media.entries().items()}

    def _entry(self, lesson_id, revision=None):
        entry=self.media.entries().get(lesson_id)
        if not entry or (revision is not None and revision!=entry['revision']):
            raise HTTPException(404,'This approved video is unavailable. Ask your trainer.')
        return entry

    def questions(self, lesson_id):
        lesson=self.lessons[lesson_id]
        question=lesson.get('question')
        if question:
            first=(question['prompt'],str(question['options'][question['answer']]))
        else:
            topic=lesson['module']
            prompt={'Cash advances':'Does an Approved cash advance prove the employee already received cash?',
                    'Attendance':'May you replace missing actual time evidence with scheduled time without supervisor review?',
                    'Schedules':'Do edits after publishing automatically update the published employee schedule?',
                    'People & HR':'Should staff change their own employment record or rate without authorization?',
                    'Payroll':'Does preparing a draft prove payroll has already been paid?'}.get(topic,'Should you bypass the responsible supervisor or Owner to finish this action faster?')
            first=(prompt+' Answer yes or no.','no')
        second=('May you use another employee’s private live password or PIN in this isolated practice? Answer yes or no.','no')
        if lesson_id == 'payslip':
            second=('If your approved hours or pay look wrong, should you ask payroll to check them? Answer yes or no.','yes')
        return (first,second)

    def state(self,learner_id,role,lesson_id,revision=None):
        entry=self._entry(lesson_id,revision)
        key=(learner_id,role,lesson_id,VERSION,entry['revision'])
        with self.connect() as db:
            row=db.execute('SELECT acknowledged,passed FROM video_prelessons WHERE learner_id=? AND role=? AND lesson_id=? AND version=? AND revision=?',key).fetchone()
        result={'revision':entry['revision'],'acknowledged':bool(row and row[0]),'passed':bool(row and row[1])}
        if result['acknowledged'] and not result['passed']:
            result['questions']=[{'id':str(i),'prompt':prompt,**({'options':self.lessons[lesson_id]['question']['options']} if i==0 and self.lessons[lesson_id].get('question') else {})} for i,(prompt,_) in enumerate(self.questions(lesson_id))]
        return result

    def acknowledge(self,learner_id,role,lesson_id,revision):
        entry=self._entry(lesson_id,revision)
        with self.connect() as db:
            db.execute('INSERT INTO video_prelessons VALUES(?,?,?,?,?,1,0) ON CONFLICT(learner_id,role,lesson_id,version,revision) DO UPDATE SET acknowledged=1',(learner_id,role,lesson_id,VERSION,entry['revision']))
        return self.state(learner_id,role,lesson_id,revision)

    def check(self,learner_id,role,lesson_id,revision,answers):
        current=self.state(learner_id,role,lesson_id,revision)
        if not current['acknowledged']:raise HTTPException(409,'Finish the approved video first.')
        norm=lambda x:' '.join(str(x).strip().lower().replace(',','').split())
        questions=self.questions(lesson_id)
        if len(answers)!=len(questions):raise HTTPException(422,'Answer both questions.')
        passed=all(norm(answer)==norm(expected) for answer,(_,expected) in zip(answers,questions))
        if passed:
            with self.connect() as db:
                db.execute('UPDATE video_prelessons SET passed=1 WHERE learner_id=? AND role=? AND lesson_id=? AND version=? AND revision=?',(learner_id,role,lesson_id,VERSION,revision))
        return {**self.state(learner_id,role,lesson_id,revision),'feedback':'You may start practice.' if passed else 'Review the demonstrated workflow and try again.'}

    def require(self, learner_id, role,lesson_id):
        if lesson_id in self.media.entries() and not self.state(learner_id,role,lesson_id)['passed']:
            raise HTTPException(409,'Watch the approved lesson video and pass both questions first.')

    def video(self,lesson_id,revision):
        return FileResponse(self._entry(lesson_id,revision)['path'],media_type='video/mp4',headers={'Cache-Control':'no-store'})
