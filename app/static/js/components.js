// Why: see docs/adr/0046-csp-safe-page-wiring.md; loaded before the deferred Alpine, so alpine:init has not fired.

// Why: English is the message id (#152), so a missing Polish entry shows the English text.
var i18nCatalog = null;
function gettext(message) {
    if (i18nCatalog === null) {
        var block = document.getElementById('i18n-catalog');
        try {
            i18nCatalog = block ? JSON.parse(block.textContent) : {};
        } catch (e) {
            i18nCatalog = {};
        }
    }
    var translated = i18nCatalog[message];
    return typeof translated === 'string' && translated ? translated : message;
}

// Why: English has two plural forms and Polish three, so a Polish entry is a list of three.
function ngettext(singular, plural, n) {
    gettext(singular);
    var forms = i18nCatalog[singular];
    if (!Array.isArray(forms)) return n === 1 ? singular : plural;
    var tens = n % 100, units = n % 10;
    var index = n === 1 ? 0 : units >= 2 && units <= 4 && (tens < 10 || tens >= 20) ? 1 : 2;
    return forms[index] || (n === 1 ? singular : plural);
}

function bottomBar() {
    return {
        openMenu: null,
        get moreOpen() {
            return (this.openMenu === 'more').toString();
        },
        closeMenu() {
            if (!this.openMenu) return;
            this.openMenu = null;
            this.$refs.moreButton.focus();
        },
        leaveMenu(event) {
            if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) this.openMenu = null;
        }
    };
}

function llmProviderForm() {
    return {
        provider: 'anthropic',
        models: {
            'anthropic': 'anthropic/claude-sonnet-4-20250514',
            'openai': 'openai/gpt-4o-mini',
            'gemini': 'gemini/gemini-3-flash-preview',
            'mistral': 'mistral/mistral-small-latest',
            'groq': 'groq/llama-3.3-70b-versatile',
            'xai': 'xai/grok-4.7',
            'ollama': 'ollama/llama3.2',
            'other': ''
        },
        model: 'anthropic/claude-sonnet-4-20250514',
        isOther: false,
        setProvider(event) {
            var val = event.target.value;
            this.provider = val;
            this.isOther = val === 'other';
            if (!this.isOther) this.model = this.models[val];
        }
    };
}

function experimentForm() {
    const colors = ['#22c55e', '#ef4444', '#3b82f6', '#eab308', '#a855f7', '#f97316'];
    let ci = 0;
    return {
        metrics: [
            {name: '', color: '#22c55e', kind: 'duration', target: '', period: 'week', source_match: ''}
        ],
        newMetric() {
            ci = (ci + 1) % colors.length;
            return {name: '', color: colors[ci], kind: 'count', target: '', period: 'week', source_match: ''};
        },
        hasDuration() {
            return this.metrics.some(m => m.kind === 'duration');
        },
        // Why: the CSP build refuses the assignment x-model would generate for m.kind; writing through this.metrics stays reactive.
        setField(index, key, event) {
            this.metrics[index][key] = event.target.value;
        }
    }
}

// Why: a hit inside a collapsed section would look like no hit at all, so a section holding a match opens.
function libraryFilter() {
    return {
        query: '',
        section: '',
        apply() {
            const needle = this.query.trim().toLowerCase();
            const section = this.section;
            document.querySelectorAll('[data-library-block]').forEach(function (block) {
                if (section !== '' && block.dataset.libraryBlock !== section) {
                    block.hidden = true;
                    return;
                }
                block.hidden = false;
                let matches = 0;
                block.querySelectorAll('[data-library-name]').forEach(function (row) {
                    const haystack = (row.dataset.libraryName + ' ' + (row.dataset.libraryTags || '')).toLowerCase();
                    const hit = needle === '' || haystack.indexOf(needle) !== -1;
                    row.hidden = !hit;
                    if (hit) matches += 1;
                });
                if (needle !== '') block.open = matches > 0;
                else if (section !== '') block.open = true;
                block.querySelectorAll('[data-library-hidden]').forEach(function (group) {
                    group.open = needle !== '' && group.querySelector('[data-library-name]:not([hidden])') !== null;
                });
            });
        }
    };
}

function wodConfirmForm(baseCount, maxRows) {
    return {
        base: baseCount,
        maxRows: maxRows,
        extraRows: [],
        // Why: confirm_wod rejects the whole submission past its entry bound, which would cost the user every row typed.
        get atLimit() {
            return this.base + this.extraRows.length >= this.maxRows;
        },
        // Why: rows go at the end with an index past every existing one, so no entry_N_* field name is renumbered or reused.
        addRow(movement, setNumber, equipment) {
            if (this.atLimit) return;
            this.extraRows.push({
                index: this.base + this.extraRows.length,
                movement: movement,
                setNumber: setNumber,
                equipment: equipment || ''
            });
        },
        // Why: an added row's state is only where it started, so the set is read from the row's own fields.
        addSet(buttonEl) {
            const tr = buttonEl.closest('tr');
            const movementSelect = tr.querySelector('select[name$="_movement"]');
            const setNumberInput = tr.querySelector('input[name$="_set_number"]');
            const equipmentSelect = tr.querySelector('select[name$="_equipment"]');
            const movement = movementSelect ? movementSelect.value : '';
            const currentSetNumber = parseInt(setNumberInput && setNumberInput.value, 10) || 0;
            // Why: another set keeps the equipment: the dumbbell does not change mid-movement.
            this.addRow(movement, currentSetNumber + 1, equipmentSelect ? equipmentSelect.value : '');
        },
        // Why: cloning as addSet does would pre-fill someone else's movement and start the new exercise at set 2.
        addExercise() {
            this.addRow('', 1);
        },
        // Why: the server reads entry_count to know how many rows to expect.
        syncCount() {
            this.$refs.entryCount.value = this.base + this.extraRows.length;
        }
    };
}

// Why: Alpine chains nested x-data scopes, so addSet($el) in a row resolves the form's method; this one must not define it.
function movementRow() {
    return {
        query: '',
        ready: false,
        init() {
            // Why: shown only once Alpine runs, or a user whose scripts failed would get a search box that filters nothing.
            this.ready = true;
            this.promoteRecent();
        },
        // Why: the rest keeps library order, so a user who knows where a movement lives still finds it there.
        promoteRecent() {
            const select = this.$refs.select;
            if (!select) return;
            const recent = select.querySelectorAll('option[data-recent="1"]');
            if (!recent.length) return;
            const group = document.createElement('optgroup');
            group.label = gettext('Recently used');
            recent.forEach(function (opt) {
                const clone = opt.cloneNode(true);
                // Why: otherwise one select carries two selected options, the original and its copy.
                clone.selected = false;
                group.appendChild(clone);
            });
            select.insertBefore(group, select.firstElementChild.nextSibling);
        },
        // Why: older Safari ignores hidden on an <option>; the grouping and native type-ahead still work there.
        filter() {
            const select = this.$refs.select;
            if (!select) return;
            const needle = this.query.trim().toLowerCase();
            select.querySelectorAll('option').forEach(function (opt) {
                if (!opt.value) return;
                const haystack = (opt.value + ' ' + (opt.dataset.tags || '')).toLowerCase();
                opt.hidden = needle !== '' && haystack.indexOf(needle) === -1;
            });
        }
    };
}

document.addEventListener('alpine:init', function () {
    Alpine.data('bottomBar', bottomBar);
    Alpine.data('llmProviderForm', llmProviderForm);
    Alpine.data('experimentForm', experimentForm);
    Alpine.data('libraryFilter', libraryFilter);
    Alpine.data('wodConfirmForm', wodConfirmForm);
    Alpine.data('movementRow', movementRow);
});
