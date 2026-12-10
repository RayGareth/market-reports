document.addEventListener('DOMContentLoaded',()=>{const form=document.getElementById('market-quiz');const feedback=document.getElementById('quiz-feedback');if(!form||!feedback)return;form.addEventListener('submit',event=>{event.preventDefault();const chosen=new FormData(form).get('answer');if(chosen===null)return;const dynamic=form.hasAttribute('data-answer'),correct=dynamic?chosen===form.dataset.answer:chosen==='2';feedback.hidden=false;feedback.className='quiz-feedback '+(correct?'correct':'incorrect');feedback.replaceChildren();const title=document.createElement('strong');title.textContent=correct?'정답이야! ✓':'아쉬워! 정답을 확인해 보자.';const detail=document.createElement('p');const explanation=feedback.dataset.explanation||'한국 정규장이 마감되기 전이었기 때문에 최근 확정 종가를 사용했고, 미국은 10월 9일 종가를 사용했습니다.';detail.textContent=correct?explanation:'정답은 '+(dynamic?Number(form.dataset.answer)+1+'번':'②번')+'이야. '+explanation;feedback.append(title,detail)});form.addEventListener('reset',()=>{feedback.hidden=true;feedback.replaceChildren();feedback.className='quiz-feedback'})});
document.addEventListener('DOMContentLoaded', () => {
  for (const form of document.querySelectorAll('[data-interactive-quiz]')) {
    const submit = form.querySelector('button[type="submit"]');
    const feedback = form.querySelector('.quiz-feedback');
    const answer = form.querySelectorAll('input[name="answer"]')[Number(form.dataset.answer)];
    const answerText = answer.labels[0].querySelector('span').textContent;

    function clearFeedback() {
      feedback.hidden = true;
      feedback.classList.remove('correct', 'incorrect');
      feedback.replaceChildren();
    }

    form.addEventListener('change', () => {
      submit.disabled = !form.querySelector('input[name="answer"]:checked');
      clearFeedback();
    });
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const selected = form.querySelector('input[name="answer"]:checked');
      if (!selected) return;
      const correct = selected === answer;
      const result = document.createElement('strong');
      result.textContent = correct ? '정답이에요.' : '오답이에요.';
      const detail = document.createElement('p');
      detail.textContent = `정답 · ${answerText} | ${feedback.dataset.explanation}`;
      feedback.classList.toggle('correct', correct);
      feedback.classList.toggle('incorrect', !correct);
      feedback.replaceChildren(result, detail);
      feedback.hidden = false;
    });
    form.addEventListener('reset', () => {
      submit.disabled = true;
      clearFeedback();
    });
    submit.disabled = !form.querySelector('input[name="answer"]:checked');
  }
});
