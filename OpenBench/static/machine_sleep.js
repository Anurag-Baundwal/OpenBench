// Sleep / Wake controls of the Machines pages (Templates/OpenBench/Blocks/machine_controls.html).
//
// The Machines acted on carry their state in data-state: the ticked checkboxes on
// /machines/, or a hidden input on /machines/<id>/. The states are those of
// OpenBench/machine_sleep.py:status(). A button is live only if it would do
// something for one of those Machines. Wake is shown for Machines that sleep,
// Cancel Timer for ones with a timer, both for a selection with both kinds.
//
// The box beside Set Timer says how its text is read, by the same rules as
// machine_sleep.py:parse_minutes(), which the server applies again.

document.addEventListener('DOMContentLoaded', function() {

    const form = document.getElementById('machine-control');
    if (!form)
        return;

    const AWAKE  = ['working', 'idle', 'timer', 'waking'];
    const ASLEEP = ['asleep', 'stopping', 'finishing'];

    const box  = form.querySelector('input[name="duration"]');
    const note = form.querySelector('.sleep-readout');
    const all  = form.querySelector('.pick-all');
    const picks = [...form.querySelectorAll('.pick')];

    function states() {
        return [...form.querySelectorAll('input[name="machines"]')]
            .filter(input => input.type !== 'checkbox' || input.checked)
            .map(input => input.dataset.state);
    }

    function set(action, enabled, shown = true) {
        const button = form.querySelector('button[value="' + action + '"]');
        button.disabled = !enabled;
        button.classList.toggle('btn-disabled', !enabled);
        button.style.display = shown ? '' : 'none';
    }

    function update() {
        const found  = states();
        const awake  = found.some(state => AWAKE.includes(state));
        const asleep = found.some(state => ASLEEP.includes(state));
        const timed  = found.includes('timer');

        set('SLEEP',  found.some(state => state !== 'asleep' && state !== 'stopping'));
        set('FINISH', awake);
        set('TIMER',  awake);
        set('WAKE',   asleep, asleep || !timed);
        set('CANCEL', timed, timed);
        box.disabled = !awake;
    }

    function parse_minutes(text) {
        const t = text.trim().toLowerCase();
        let m;
        if ((m = t.match(/^\d+$/)))
            return Number(t);
        if ((m = t.match(/^(\d+):([0-5]\d)$/)))
            return Number(m[1]) * 60 + Number(m[2]);
        if ((m = t.match(/^(?:(\d+(?:\.\d+)?)\s*h(?:ours?|rs?)?)?\s*(?:(\d+)\s*(?:m(?:in(?:ute)?s?)?)?)?$/)) && (m[1] || m[2]))
            return Math.round(Number(m[1] || 0) * 60) + Number(m[2] || 0);
        return NaN;
    }

    function spell(total) {
        const hours = Math.floor(total / 60), minutes = total % 60;
        return [hours   && hours   + (hours   === 1 ? ' hour'   : ' hours'),
                minutes && minutes + (minutes === 1 ? ' minute' : ' minutes')].filter(Boolean).join(' ');
    }

    function readout() {
        const total = parse_minutes(box.value);
        note.textContent = box.value.trim() === ''        ? 'minutes, or hours as 3h'
                         : isNaN(total)                   ? 'use minutes (90), or 3h, 2h 30m'
                         : total < 1 || total > 7 * 1440  ? 'between 1 minute and 7 days'
                         : spell(total);
    }

    if (all)
        all.addEventListener('change', () => { picks.forEach(pick => pick.checked = all.checked); update(); });

    picks.forEach(pick => pick.addEventListener('change', () => {
        if (all) all.checked = picks.length > 0 && picks.every(x => x.checked);
        update();
    }));

    box.addEventListener('input', readout);

    update();
    readout();
});
