// Sleep / Wake controls of the Machines pages (Templates/OpenBench/Blocks/machine_controls.html).
//
// The Machines acted on carry their state in data-state: the ticked checkboxes on
// /machines/, or a hidden input on /machines/<id>/. The states are those of
// OpenBench/machine_sleep.py:status(). Only the buttons that would do something for
// one of those Machines are shown, and nothing at all while no Machine is ticked.
//
// Sleep after timer opens a number box, holding 60, and its unit. The button beside
// them says how long it will be, by the same rules as machine_sleep.py:parse_minutes(),
// which the server applies again.

document.addEventListener('DOMContentLoaded', function() {

    const form = document.getElementById('machine-control');
    if (!form)
        return;

    const AWAKE  = ['working', 'idle', 'timer', 'waking'];
    const ASLEEP = ['asleep', 'stopping', 'finishing'];

    const controls = form.querySelector('.machine-controls-box');
    const opener   = form.querySelector('.sleep-timer-open');
    const timer    = form.querySelector('.sleep-timer');
    const box      = form.querySelector('input[name="duration"]');
    const unit     = form.querySelector('select[name="unit"]');
    const submit   = form.querySelector('button[value="TIMER"]');
    const all      = form.querySelector('.pick-all');
    const picks    = [...form.querySelectorAll('.pick')];

    let opened = false;

    function states() {
        return [...form.querySelectorAll('input[name="machines"]')]
            .filter(input => input.type !== 'checkbox' || input.checked)
            .map(input => input.dataset.state);
    }

    function show(element, shown) {
        element.style.display = shown ? '' : 'none';
    }

    function button(action) {
        return form.querySelector('button[value="' + action + '"]');
    }

    function minutes() {
        const text  = box.value.trim();
        const total = unit.value === 'h' && /^\d+(\.\d+)?$/.test(text) ? Math.round(Number(text) * 60)
                    : unit.value === 'm' && /^\d+$/.test(text)         ? Number(text) : NaN;
        return total >= 1 && total <= 7 * 1440 ? total : null;
    }

    function spell(total) {
        const hours = Math.floor(total / 60), mins = total % 60;
        return [hours && hours + (hours === 1 ? ' hour'   : ' hours'),
                mins  && mins  + (mins  === 1 ? ' minute' : ' minutes')].filter(Boolean).join(' ');
    }

    function readout() {
        const total = minutes();
        submit.textContent = total ? 'Sleep in ' + spell(total) : 'Sleep in ...';
        if (total || box.value.trim() === '')
            box.classList.remove('invalid');
        else
            box.classList.add('invalid');
    }

    function update() {
        const found  = states();
        const awake  = found.some(state => AWAKE.includes(state));
        const asleep = found.some(state => ASLEEP.includes(state));
        const now    = found.some(state => state !== 'asleep' && state !== 'stopping');
        const timed  = found.includes('timer');
        const [sleep_row, wake_row] = controls.querySelectorAll(':scope > .machine-controls');

        show(controls,  found.length > 0);
        show(sleep_row, now);
        show(wake_row,  asleep || timed);

        show(button('SLEEP'),  now);
        show(button('FINISH'), awake);
        show(opener, awake && !opened);
        show(timer,  awake && opened);
        show(button('WAKE'),   asleep);
        show(button('CANCEL'), timed);
    }

    function open() {
        opened = true;
        if (box.value.trim() === '') {
            box.value  = '60';
            unit.value = 'm';
        }
        readout();
        update();
        box.focus();
        box.select();
    }

    function close() {
        opened = false;
        update();
    }

    opener.addEventListener('click', open);

    box.addEventListener('input', readout);
    unit.addEventListener('change', readout);

    // Enter in the box sets the timer. Left alone, it would press the form's first
    // button, Sleep now. Escape closes the timer again
    box.addEventListener('keydown', function(event) {
        if (event.key === 'Enter') {
            event.preventDefault();
            form.requestSubmit(submit);
        }
        else if (event.key === 'Escape')
            close();
    });

    // A timer that cannot be read is not sent. base.html has already marked the form
    // as submitting, to stop duplicates, so that mark is taken off again
    form.addEventListener('submit', function(event) {
        if (event.submitter === submit && !minutes()) {
            event.preventDefault();
            delete form.dataset.submitting;
            box.classList.add('invalid');
            box.focus();
        }
    });

    if (all)
        all.addEventListener('change', () => { picks.forEach(pick => pick.checked = all.checked); update(); });

    picks.forEach(pick => pick.addEventListener('change', () => {
        if (all) all.checked = picks.length > 0 && picks.every(x => x.checked);
        update();
    }));

    readout();
    update();
});
