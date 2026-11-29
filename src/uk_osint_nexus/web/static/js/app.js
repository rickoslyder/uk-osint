// UK OSINT Nexus - Thin DOM Shell backed by pure OSINTState reducer

class OSINTApp {
    constructor() {
        this.state = window.OSINTState.createInitialState();
        this.searchAbortController = null;
        this.modalAbortController = null;
        this.activeModalEl = null;
        this._lastRenderedData = null;
        this.initializeElements();
        this.bindEvents();
        this.renderState();
    }

    dispatch(action) {
        this.state = window.OSINTState.reduceAppState(this.state, action);
        this.renderState();
        return this.state;
    }

    initializeElements() {
        this.searchInput = document.getElementById('search-input');
        this.searchBtn = document.getElementById('search-btn');
        this.cancelSearchBtn = document.getElementById('cancel-search-btn');
        this.errorBanner = document.getElementById('search-error-banner');
        this.errorBannerMsg = document.getElementById('search-error-message');
        this.retrySearchBtn = document.getElementById('retry-search-btn');
        this.sourceStatusBar = document.getElementById('source-status-bar');

        this.searchOptions = {};
        for (const entry of window.OSINTState.SOURCE_CHECKBOX_MAP) {
            this.searchOptions[entry.key] = document.getElementById(entry.elementId);
        }

        this.resultsSection = document.getElementById('results-section');
        this.loadingEl = document.getElementById('loading');
        this.tabContainer = document.getElementById('tabs');

        this.containers = {
            companies: document.getElementById('companies-content'),
            officers: document.getElementById('officers-content'),
            vehicles: document.getElementById('vehicles-content'),
            legal: document.getElementById('legal-content'),
            contracts: document.getElementById('contracts-content'),
            charities: document.getElementById('charities-content'),
            fca: document.getElementById('fca-content'),
            donations: document.getElementById('donations-content'),
            crimes: document.getElementById('crimes-content'),
            correlations: document.getElementById('correlations-content'),
            insolvency: document.getElementById('insolvency-content'),
            disqualified: document.getElementById('disqualified-content'),
            sanctions: document.getElementById('sanctions-content'),
            gazette: document.getElementById('gazette-content'),
            property: document.getElementById('property-content'),
            food: document.getElementById('food-content'),
            cqc: document.getElementById('cqc-content'),
        };
    }

    bindEvents() {
        this.searchBtn.addEventListener('click', () => this.performSearch());
        this.searchInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') this.performSearch();
        });

        if (this.cancelSearchBtn) {
            this.cancelSearchBtn.addEventListener('click', () => this.cancelSearch());
        }
        if (this.retrySearchBtn) {
            this.retrySearchBtn.addEventListener('click', () => this.performSearch());
        }

        document.querySelectorAll('.tab').forEach((tab) => {
            tab.addEventListener('click', () => {
                this.dispatch({ type: 'SELECT_TAB', tab: tab.dataset.tab });
            });
        });

        document.querySelectorAll('.export-btn').forEach((btn) => {
            btn.addEventListener('click', () => this.exportResults(btn.dataset.format));
        });

        // Delegated click handler (eliminates unsafe inline onclick string interpolation)
        this.resultsSection.addEventListener('click', (e) => {
            const target = e.target.closest('[data-action]');
            if (!target) return;
            const action = target.dataset.action;
            if (action === 'view-company' && target.dataset.companyNumber) {
                this.viewCompany(target.dataset.companyNumber);
            } else if (action === 'search-query' && target.dataset.query) {
                this.searchQuery(target.dataset.query);
            }
        });

        // Abort any in-flight fetches on page unload / navigation
        const cleanup = () => this.abortAll();
        window.addEventListener('pagehide', cleanup);
        window.addEventListener('beforeunload', cleanup);
    }

    abortAll() {
        if (this.searchAbortController) {
            this.searchAbortController.abort();
            this.searchAbortController = null;
        }
        if (this.modalAbortController) {
            this.modalAbortController.abort();
            this.modalAbortController = null;
        }
    }

    getOptionValues() {
        const values = {};
        for (const entry of window.OSINTState.SOURCE_CHECKBOX_MAP) {
            const el = this.searchOptions[entry.key];
            values[entry.key] = el ? Boolean(el.checked) : entry.defaultChecked;
        }
        return values;
    }

    cancelSearch() {
        if (this.searchAbortController) {
            this.searchAbortController.abort();
            this.searchAbortController = null;
        }
        this.dispatch({ type: 'SEARCH_CANCEL' });
    }

    async performSearch() {
        const query = this.searchInput.value.trim();
        if (!query) {
            this.showNotification('Please enter a search query', 'warning');
            return;
        }

        const { params, enabledCount } = window.OSINTState.buildSearchParams(
            query,
            this.getOptionValues(),
            { max_results: 20, correlate: true }
        );
        if (enabledCount === 0) {
            this.showNotification('Please select at least one data source', 'warning');
            return;
        }

        // Cancel any previous in-flight search cleanly
        if (this.searchAbortController) {
            this.searchAbortController.abort();
        }
        const controller = new AbortController();
        this.searchAbortController = controller;

        const nextState = this.dispatch({ type: 'SEARCH_START', query });
        const requestId = nextState.search.requestId;

        try {
            const response = await fetch(`/api/search?${params.toString()}`, {
                signal: controller.signal,
            });
            if (!response.ok) {
                let detail = response.statusText || `HTTP ${response.status}`;
                try {
                    const body = await response.json();
                    if (body && body.detail !== undefined) {
                        detail = window.OSINTState.formatApiErrorDetail(body.detail, detail);
                    }
                } catch {
                    // Non-JSON error body
                }
                throw new Error(detail);
            }
            const data = await response.json();
            const settled = this.dispatch({ type: 'SEARCH_SUCCESS', requestId, data });
            if (settled.search.requestId === requestId) {
                if (settled.search.phase === 'partial') {
                    const failed = Object.keys((data && data.errors) || {});
                    this.showNotification(
                        `Partial results — errors from: ${failed.join(', ')}`,
                        'warning'
                    );
                }
            }
        } catch (error) {
            const isAbort = error && error.name === 'AbortError';
            this.dispatch({
                type: 'SEARCH_ERROR',
                requestId,
                isAbort,
                error: error ? error.message : 'Search failed',
            });
            if (!isAbort && this.state.search.requestId === requestId) {
                this.showNotification(`Search failed: ${error.message}`, 'error');
            }
        } finally {
            if (this.searchAbortController === controller) {
                this.searchAbortController = null;
            }
        }
    }

    renderState() {
        const { search, activeTab, modal } = this.state;

        // Loading indicator
        const isLoading = search.phase === 'loading';
        this.loadingEl.classList.toggle('active', isLoading);
        this.searchBtn.disabled = isLoading;

        // Error banner (guarantees user is never trapped on a blank screen)
        if (this.errorBanner && this.errorBannerMsg) {
            const showError = search.phase === 'error' && Boolean(search.error);
            this.errorBanner.classList.toggle('active', showError);
            this.errorBannerMsg.textContent = showError ? search.error : '';
        }

        // Results panel (memoize by data reference so tab/modal clicks preserve scroll/DOM)
        const hasData = Boolean(search.data);
        const showResults = hasData && search.phase !== 'loading';
        this.resultsSection.classList.toggle('active', showResults);
        if (!hasData) {
            this._lastRenderedData = null;
        } else if (showResults && search.data !== this._lastRenderedData) {
            this.renderSearchData(search.data);
            this._lastRenderedData = search.data;
        }

        // Active tab
        document.querySelectorAll('.tab').forEach((tab) => {
            tab.classList.toggle('active', tab.dataset.tab === activeTab);
        });
        document.querySelectorAll('.tab-content').forEach((content) => {
            content.classList.toggle('active', content.id === `${activeTab}-content`);
        });

        // Company modal
        this.renderModal(modal);
    }

    renderSearchData(data) {
        const counts = window.OSINTState.getTabCounts(data);
        for (const [tabName, count] of Object.entries(counts)) {
            this.updateTabCount(tabName, count);
        }

        this.renderSourceStatusBar(data.source_outcomes || [], data.errors || {});
        this.renderCompanies(data.companies || []);
        this.renderOfficers(data.officers || [], data.psc_records || []);
        this.renderVehicles(data.vehicles || []);
        this.renderLegalCases(data.legal_cases || []);
        this.renderContracts(data.contracts || []);
        this.renderCharities(data.charities || []);
        this.renderFCA(data.fca_firms || [], data.fca_individuals || []);
        this.renderDonations(data.donations || []);
        this.renderCrimes(data.crimes || []);
        this.renderCorrelations(data.correlations || []);
        this.renderInsolvency(data.insolvency_records || []);
        this.renderDisqualified(data.disqualified_directors || []);
        this.renderSanctions(data.sanctioned_entities || []);
        this.renderGazette(data.gazette_notices || []);
        this.renderProperty(data.property_transactions || []);
        this.renderFood(data.food_establishments || []);
        this.renderCQC(data.cqc_locations || []);

        const totalEl = document.getElementById('total-results');
        const tsEl = document.getElementById('search-timestamp');
        if (totalEl) totalEl.textContent = String(data.total_results || 0);
        if (tsEl) tsEl.textContent = data.timestamp ? new Date(data.timestamp).toLocaleString() : '';
    }

    renderSourceStatusBar(outcomes, errors) {
        if (!this.sourceStatusBar) return;
        const failed = outcomes.filter((o) => o.status === 'error' || o.status === 'timeout');
        const circuitOpen = outcomes.filter((o) => o.status === 'skipped_circuit_open');
        if (!failed.length && !circuitOpen.length && !Object.keys(errors).length) {
            this.sourceStatusBar.innerHTML = '';
            this.sourceStatusBar.classList.remove('active');
            return;
        }
        const esc = window.OSINTState.escapeHtml;
        const chips = [
            ...failed.map(
                (o) =>
                    `<span class="status-chip status-chip-error" title="${esc(o.error || o.status)}">${esc(o.source)}: ${esc(o.status)}</span>`
            ),
            ...circuitOpen.map(
                (o) =>
                    `<span class="status-chip status-chip-warning" title="${esc(o.error || 'Circuit breaker open')}">${esc(o.source)}: paused</span>`
            ),
        ];
        if (!chips.length) {
            for (const [source, err] of Object.entries(errors)) {
                chips.push(
                    `<span class="status-chip status-chip-error" title="${esc(err)}">${esc(source)}: error</span>`
                );
            }
        }
        this.sourceStatusBar.innerHTML = `<span class="status-bar-label">Source issues:</span> ${chips.join('')}`;
        this.sourceStatusBar.classList.add('active');
    }

    updateTabCount(tabName, count) {
        const tab = document.querySelector(`.tab[data-tab="${tabName}"]`);
        const countEl = tab ? tab.querySelector('.tab-count') : null;
        if (countEl) {
            countEl.textContent = String(count);
        }
    }

    renderCompanies(companies) {
        if (!companies.length) {
            this.containers.companies.innerHTML = this.emptyState('No companies found');
            return;
        }
        this.containers.companies.innerHTML = `<div class="card-grid">${companies
            .map((c) => this.companyCard(c))
            .join('')}</div>`;
    }

    companyCard(company) {
        const esc = window.OSINTState.escapeHtml;
        const status = company.company_status || 'Unknown';
        const statusClass = status.toLowerCase() === 'active' ? 'badge-success' : 'badge-danger';
        return `
            <div class="card clickable" data-action="view-company" data-company-number="${esc(company.company_number)}">
                <div class="card-header">
                    <div>
                        <div class="card-title truncate">${esc(company.company_name)}</div>
                        <div class="card-subtitle">${esc(company.company_number)}</div>
                    </div>
                    <span class="badge ${statusClass}">${esc(status)}</span>
                </div>
                <div class="card-body">
                    <div class="card-row">
                        <span class="card-label">Type</span>
                        <span class="card-value">${esc(company.company_type || '-')}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">Incorporated</span>
                        <span class="card-value">${esc(this.formatDate(company.date_of_creation))}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">SIC Codes</span>
                        <span class="card-value">${esc((company.sic_codes || []).slice(0, 2).join(', ') || '-')}</span>
                    </div>
                    ${
                        company.registered_office_address
                            ? `<div class="card-row">
                                   <span class="card-label">Address</span>
                                   <span class="card-value truncate" style="max-width: 200px">${esc(this.formatAddress(company.registered_office_address))}</span>
                               </div>`
                            : ''
                    }
                </div>
            </div>
        `;
    }

    renderOfficers(officers, pscRecords) {
        const esc = window.OSINTState.escapeHtml;
        if (!officers.length && !pscRecords.length) {
            this.containers.officers.innerHTML = this.emptyState('No officers or PSC records found');
            return;
        }
        let html = '';
        if (officers.length) {
            html += `
                <table class="data-table">
                    <thead>
                        <tr><th>Name</th><th>Role</th><th>Company</th><th>Appointed</th><th>Status</th></tr>
                    </thead>
                    <tbody>
                        ${officers
                            .map(
                                (o) => `
                            <tr>
                                <td><strong>${esc(o.name)}</strong></td>
                                <td>${esc(o.role || '-')}</td>
                                <td class="clickable" data-action="search-query" data-query="${esc(o.company_name || '')}">${esc(o.company_name || '-')}</td>
                                <td>${esc(this.formatDate(o.appointed_on))}</td>
                                <td>${
                                    o.resigned_on
                                        ? '<span class="badge badge-danger">Resigned</span>'
                                        : '<span class="badge badge-success">Active</span>'
                                }</td>
                            </tr>`
                            )
                            .join('')}
                    </tbody>
                </table>`;
        }
        if (pscRecords.length) {
            html += `
                <h3 style="margin: 1.5rem 0 1rem;">Persons with Significant Control (${pscRecords.length})</h3>
                <table class="data-table">
                    <thead>
                        <tr><th>Name</th><th>Company #</th><th>Kind</th><th>Notified</th><th>Control</th></tr>
                    </thead>
                    <tbody>
                        ${pscRecords
                            .map(
                                (p) => `
                            <tr>
                                <td><strong>${esc(p.name)}</strong></td>
                                <td>${esc(p.company_number)}</td>
                                <td>${esc(p.kind || '-')}</td>
                                <td>${esc(this.formatDate(p.notified_on))}</td>
                                <td>${esc((p.natures_of_control || []).slice(0, 2).join(', ') || '-')}</td>
                            </tr>`
                            )
                            .join('')}
                    </tbody>
                </table>`;
        }
        this.containers.officers.innerHTML = html;
    }

    renderInsolvency(records) {
        const esc = window.OSINTState.escapeHtml;
        if (!records.length) {
            this.containers.insolvency.innerHTML = this.emptyState('No insolvency records found');
            return;
        }
        this.containers.insolvency.innerHTML = `
            <table class="data-table">
                <thead>
                    <tr><th>Name</th><th>Type</th><th>Status</th><th>Court</th><th>Date</th></tr>
                </thead>
                <tbody>
                    ${records
                        .map(
                            (r) => `
                        <tr>
                            <td><strong>${esc(r.forenames || '')} ${esc(r.surname)}</strong></td>
                            <td><span class="badge badge-warning">${esc(r.case_type || '-')}</span></td>
                            <td>${esc(r.status || '-')}</td>
                            <td>${esc(r.court || '-')}</td>
                            <td>${esc(this.formatDate(r.start_date))}</td>
                        </tr>`
                        )
                        .join('')}
                </tbody>
            </table>`;
    }

    renderDisqualified(directors) {
        const esc = window.OSINTState.escapeHtml;
        if (!directors.length) {
            this.containers.disqualified.innerHTML = this.emptyState('No disqualified directors found');
            return;
        }
        this.containers.disqualified.innerHTML = `
            <table class="data-table">
                <thead>
                    <tr><th>Name</th><th>From</th><th>Until</th><th>Reason</th><th>Companies</th></tr>
                </thead>
                <tbody>
                    ${directors
                        .map(
                            (d) => `
                        <tr>
                            <td><strong>${esc(d.name)}</strong></td>
                            <td>${esc(this.formatDate(d.disqualified_from))}</td>
                            <td>${esc(this.formatDate(d.disqualified_until))}</td>
                            <td>${esc(d.reason || '-')}</td>
                            <td>${esc((d.company_names || []).slice(0, 2).join(', ') || '-')}</td>
                        </tr>`
                        )
                        .join('')}
                </tbody>
            </table>`;
    }

    renderSanctions(entities) {
        const esc = window.OSINTState.escapeHtml;
        if (!entities.length) {
            this.containers.sanctions.innerHTML = this.emptyState('No sanctioned entities found');
            return;
        }
        this.containers.sanctions.innerHTML = `
            <table class="data-table">
                <thead>
                    <tr><th>Name</th><th>Type</th><th>Regime</th><th>Nationality</th><th>Aliases</th></tr>
                </thead>
                <tbody>
                    ${entities
                        .map(
                            (e) => `
                        <tr class="sanctions-row">
                            <td><strong>${esc(e.name)}</strong></td>
                            <td><span class="badge badge-danger">${esc(e.entity_type || '-')}</span></td>
                            <td>${esc(e.regime || '-')}</td>
                            <td>${esc(e.nationality || '-')}</td>
                            <td>${esc((e.aliases || []).slice(0, 2).join(', ') || '-')}</td>
                        </tr>`
                        )
                        .join('')}
                </tbody>
            </table>`;
    }

    renderGazette(notices) {
        const esc = window.OSINTState.escapeHtml;
        if (!notices.length) {
            this.containers.gazette.innerHTML = this.emptyState('No gazette notices found');
            return;
        }
        this.containers.gazette.innerHTML = `
            <table class="data-table">
                <thead>
                    <tr><th>Title</th><th>Type</th><th>Published</th><th>Link</th></tr>
                </thead>
                <tbody>
                    ${notices
                        .map((n) => {
                            const safeUrl = window.OSINTState.sanitizeUrl(n.notice_url);
                            return `
                        <tr>
                            <td class="truncate" style="max-width: 400px">${esc(n.title)}</td>
                            <td><span class="badge badge-info">${esc(n.notice_type || '-')}</span></td>
                            <td>${esc(this.formatDate(n.publication_date))}</td>
                            <td>${
                                safeUrl
                                    ? `<a href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer" class="clickable">View</a>`
                                    : '-'
                            }</td>
                        </tr>`;
                        })
                        .join('')}
                </tbody>
            </table>`;
    }

    renderProperty(transactions) {
        const esc = window.OSINTState.escapeHtml;
        if (!transactions.length) {
            this.containers.property.innerHTML = this.emptyState(
                'No property transactions found (try a UK postcode)'
            );
            return;
        }
        this.containers.property.innerHTML = `
            <table class="data-table">
                <thead>
                    <tr><th>Address</th><th>Price</th><th>Type</th><th>Tenure</th><th>Date</th></tr>
                </thead>
                <tbody>
                    ${transactions
                        .map(
                            (t) => `
                        <tr>
                            <td class="truncate" style="max-width: 300px">${esc(t.full_address)}</td>
                            <td><strong>${esc(this.formatCurrency(t.price))}</strong></td>
                            <td>${esc(t.property_type_name || t.property_type || '-')}</td>
                            <td>${esc(t.tenure_name || t.tenure || '-')}</td>
                            <td>${esc(this.formatDate(t.transaction_date))}</td>
                        </tr>`
                        )
                        .join('')}
                </tbody>
            </table>`;
    }

    renderFood(establishments) {
        if (!establishments.length) {
            this.containers.food.innerHTML = this.emptyState('No food establishments found');
            return;
        }
        this.containers.food.innerHTML = `<div class="card-grid">${establishments
            .map((e) => this.foodCard(e))
            .join('')}</div>`;
    }

    foodCard(establishment) {
        const esc = window.OSINTState.escapeHtml;
        const rating = establishment.rating_value || 'N/A';
        let ratingClass = 'badge-info';
        if (rating === '5' || rating === '4') ratingClass = 'badge-success';
        else if (rating === '3') ratingClass = 'badge-warning';
        else if (rating === '2' || rating === '1' || rating === '0') ratingClass = 'badge-danger';

        return `
            <div class="card">
                <div class="card-header">
                    <div>
                        <div class="card-title truncate">${esc(establishment.business_name)}</div>
                        <div class="card-subtitle">${esc(establishment.business_type || '-')}</div>
                    </div>
                    <span class="badge ${ratingClass}">Rating: ${esc(rating)}</span>
                </div>
                <div class="card-body">
                    <div class="card-row">
                        <span class="card-label">Address</span>
                        <span class="card-value truncate">${esc(establishment.address_line_1 || '')} ${esc(establishment.postcode || '')}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">Hygiene</span>
                        <span class="card-value">${esc(establishment.hygiene_score ?? '-')}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">Structural</span>
                        <span class="card-value">${esc(establishment.structural_score ?? '-')}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">Inspected</span>
                        <span class="card-value">${esc(this.formatDate(establishment.rating_date))}</span>
                    </div>
                </div>
            </div>`;
    }

    renderCQC(locations) {
        if (!locations.length) {
            this.containers.cqc.innerHTML = this.emptyState('No CQC registered providers found');
            return;
        }
        this.containers.cqc.innerHTML = `<div class="card-grid">${locations
            .map((l) => this.cqcCard(l))
            .join('')}</div>`;
    }

    cqcCard(location) {
        const esc = window.OSINTState.escapeHtml;
        const rating = location.overall_rating || 'Not rated';
        let ratingClass = 'badge-info';
        if (rating === 'Outstanding' || rating === 'Good') ratingClass = 'badge-success';
        else if (rating === 'Requires improvement') ratingClass = 'badge-warning';
        else if (rating === 'Inadequate') ratingClass = 'badge-danger';

        return `
            <div class="card">
                <div class="card-header">
                    <div>
                        <div class="card-title truncate">${esc(location.name)}</div>
                        <div class="card-subtitle">${esc(location.location_type || '-')}</div>
                    </div>
                    <span class="badge ${ratingClass}">${esc(rating)}</span>
                </div>
                <div class="card-body">
                    <div class="card-row">
                        <span class="card-label">Provider</span>
                        <span class="card-value truncate">${esc(location.provider_name || '-')}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">Address</span>
                        <span class="card-value truncate">${esc(location.town || '')} ${esc(location.postcode || '')}</span>
                    </div>
                    ${
                        location.number_of_beds
                            ? `<div class="card-row">
                                   <span class="card-label">Beds</span>
                                   <span class="card-value">${esc(location.number_of_beds)}</span>
                               </div>`
                            : ''
                    }
                    <div class="card-row">
                        <span class="card-label">Inspected</span>
                        <span class="card-value">${esc(this.formatDate(location.report_date))}</span>
                    </div>
                </div>
            </div>`;
    }

    renderVehicles(vehicles) {
        if (!vehicles.length) {
            this.containers.vehicles.innerHTML = this.emptyState('No vehicles found');
            return;
        }
        this.containers.vehicles.innerHTML = `<div class="card-grid">${vehicles
            .map((v) => this.vehicleCard(v))
            .join('')}</div>`;
    }

    vehicleCard(vehicle) {
        const esc = window.OSINTState.escapeHtml;
        const motStatus = vehicle.mot_status || 'Unknown';
        const motClass =
            motStatus === 'PASSED' || motStatus === 'Valid' ? 'badge-success' : 'badge-danger';
        return `
            <div class="card">
                <div class="card-header">
                    <div>
                        <div class="card-title">${esc(vehicle.registration_number)}</div>
                        <div class="card-subtitle">${esc(vehicle.make || '')} ${esc(vehicle.model || '')}</div>
                    </div>
                    <span class="badge ${motClass}">MOT: ${esc(motStatus)}</span>
                </div>
                <div class="card-body">
                    <div class="card-row">
                        <span class="card-label">Colour</span>
                        <span class="card-value">${esc(vehicle.colour || '-')}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">Fuel Type</span>
                        <span class="card-value">${esc(vehicle.fuel_type || '-')}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">Year</span>
                        <span class="card-value">${esc(vehicle.year_of_manufacture || '-')}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">MOT Expiry</span>
                        <span class="card-value">${esc(this.formatDate(vehicle.mot_expiry_date))}</span>
                    </div>
                    ${
                        vehicle.mot_history && vehicle.mot_history.length
                            ? `<div class="card-row">
                                   <span class="card-label">MOT Tests</span>
                                   <span class="card-value">${vehicle.mot_history.length} records</span>
                               </div>`
                            : ''
                    }
                </div>
            </div>`;
    }

    renderLegalCases(cases) {
        const esc = window.OSINTState.escapeHtml;
        if (!cases.length) {
            this.containers.legal.innerHTML = this.emptyState('No legal cases found');
            return;
        }
        this.containers.legal.innerHTML = `
            <table class="data-table">
                <thead>
                    <tr><th>Citation</th><th>Case Name</th><th>Court</th><th>Date</th><th>Link</th></tr>
                </thead>
                <tbody>
                    ${cases
                        .map((c) => {
                            const safeUrl = window.OSINTState.sanitizeUrl(c.full_text_url);
                            return `
                        <tr>
                            <td>${esc(c.neutral_citation || '-')}</td>
                            <td class="truncate" style="max-width: 300px" title="${esc(c.case_name)}">${esc(c.case_name)}</td>
                            <td>${esc(c.court || '-')}</td>
                            <td>${esc(this.formatDate(c.date_judgment))}</td>
                            <td>${
                                safeUrl
                                    ? `<a href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer" class="clickable">View</a>`
                                    : '-'
                            }</td>
                        </tr>`;
                        })
                        .join('')}
                </tbody>
            </table>`;
    }

    renderContracts(contracts) {
        const esc = window.OSINTState.escapeHtml;
        if (!contracts.length) {
            this.containers.contracts.innerHTML = this.emptyState('No contracts found');
            return;
        }
        this.containers.contracts.innerHTML = `
            <table class="data-table">
                <thead>
                    <tr><th>Title</th><th>Buyer</th><th>Supplier</th><th>Value</th><th>Status</th></tr>
                </thead>
                <tbody>
                    ${contracts
                        .map(
                            (c) => `
                        <tr>
                            <td class="truncate" style="max-width: 250px" title="${esc(c.title)}">${esc(c.title)}</td>
                            <td class="clickable" data-action="search-query" data-query="${esc(c.buyer_name || '')}">${esc(c.buyer_name || '-')}</td>
                            <td class="clickable" data-action="search-query" data-query="${esc(c.supplier_name || '')}">${esc(c.supplier_name || '-')}</td>
                            <td>${esc(this.formatCurrency(c.awarded_value || c.value_high))}</td>
                            <td><span class="badge badge-info">${esc(c.status || '-')}</span></td>
                        </tr>`
                        )
                        .join('')}
                </tbody>
            </table>`;
    }

    renderCharities(charities) {
        if (!charities.length) {
            this.containers.charities.innerHTML = this.emptyState('No charities found');
            return;
        }
        this.containers.charities.innerHTML = `<div class="card-grid">${charities
            .map((c) => this.charityCard(c))
            .join('')}</div>`;
    }

    charityCard(charity) {
        const esc = window.OSINTState.escapeHtml;
        const status = charity.charity_status || 'Unknown';
        const statusClass =
            status.toLowerCase() === 'registered' ? 'badge-success' : 'badge-warning';
        const regDate = charity.date_of_registration || charity.registration_date;

        return `
            <div class="card">
                <div class="card-header">
                    <div>
                        <div class="card-title truncate">${esc(charity.charity_name)}</div>
                        <div class="card-subtitle">Charity ${esc(charity.charity_number)}</div>
                    </div>
                    <span class="badge ${statusClass}">${esc(status)}</span>
                </div>
                <div class="card-body">
                    <div class="card-row">
                        <span class="card-label">Registered</span>
                        <span class="card-value">${esc(this.formatDate(regDate))}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">Income</span>
                        <span class="card-value">${esc(this.formatCurrency(charity.income))}</span>
                    </div>
                    <div class="card-row">
                        <span class="card-label">Spending</span>
                        <span class="card-value">${esc(this.formatCurrency(charity.spending))}</span>
                    </div>
                    ${
                        charity.activities
                            ? `<div class="card-row">
                                   <span class="card-label">Activities</span>
                                   <span class="card-value truncate" style="max-width: 200px">${esc(charity.activities)}</span>
                               </div>`
                            : ''
                    }
                </div>
            </div>`;
    }

    renderFCA(firms, individuals) {
        const esc = window.OSINTState.escapeHtml;
        if (!firms.length && !individuals.length) {
            this.containers.fca.innerHTML = this.emptyState(
                'No FCA regulated firms or individuals found'
            );
            return;
        }
        let html = '';
        if (firms.length) {
            html += `
                <h3 style="margin-bottom: 1rem;">Firms (${firms.length})</h3>
                <table class="data-table">
                    <thead><tr><th>Name</th><th>FRN</th><th>Status</th><th>Type</th></tr></thead>
                    <tbody>
                        ${firms
                            .map((f) => {
                                const frn = f.firm_reference_number || f.frn || '-';
                                return `
                            <tr>
                                <td><strong>${esc(f.firm_name)}</strong></td>
                                <td>${esc(frn)}</td>
                                <td><span class="badge ${f.status === 'Authorised' ? 'badge-success' : 'badge-warning'}">${esc(f.status || '-')}</span></td>
                                <td>${esc(f.firm_type || '-')}</td>
                            </tr>`;
                            })
                            .join('')}
                    </tbody>
                </table>`;
        }
        if (individuals.length) {
            html += `
                <h3 style="margin: 1.5rem 0 1rem;">Individuals (${individuals.length})</h3>
                <table class="data-table">
                    <thead><tr><th>Name</th><th>IRN</th><th>Status</th><th>Firm</th></tr></thead>
                    <tbody>
                        ${individuals
                            .map((i) => {
                                const irn = i.individual_reference_number || i.irn || '-';
                                return `
                            <tr>
                                <td><strong>${esc(i.name)}</strong></td>
                                <td>${esc(irn)}</td>
                                <td><span class="badge ${i.status === 'Active' ? 'badge-success' : 'badge-warning'}">${esc(i.status || '-')}</span></td>
                                <td>${esc(i.firm_name || '-')}</td>
                            </tr>`;
                            })
                            .join('')}
                    </tbody>
                </table>`;
        }
        this.containers.fca.innerHTML = html;
    }

    renderDonations(donations) {
        const esc = window.OSINTState.escapeHtml;
        if (!donations.length) {
            this.containers.donations.innerHTML = this.emptyState('No political donations found');
            return;
        }
        this.containers.donations.innerHTML = `
            <table class="data-table">
                <thead>
                    <tr><th>Donor</th><th>Recipient</th><th>Amount</th><th>Type</th><th>Date</th></tr>
                </thead>
                <tbody>
                    ${donations
                        .map(
                            (d) => `
                        <tr>
                            <td class="clickable" data-action="search-query" data-query="${esc(d.donor_name || '')}">${esc(d.donor_name)}</td>
                            <td class="clickable" data-action="search-query" data-query="${esc(d.recipient_name || '')}">${esc(d.recipient_name)}</td>
                            <td><strong>${esc(this.formatCurrency(d.amount))}</strong></td>
                            <td>${esc(d.donation_type || '-')}</td>
                            <td>${esc(this.formatDate(d.received_date || d.accepted_date))}</td>
                        </tr>`
                        )
                        .join('')}
                </tbody>
            </table>`;
    }

    renderCrimes(crimes) {
        const esc = window.OSINTState.escapeHtml;
        if (!crimes.length) {
            this.containers.crimes.innerHTML = this.emptyState(
                'No crime data found (try entering a UK postcode)'
            );
            return;
        }
        const byCategory = {};
        crimes.forEach((c) => {
            const cat = c.category || 'Unknown';
            byCategory[cat] = (byCategory[cat] || 0) + 1;
        });

        const summaryHtml = `
            <div class="crime-summary" style="margin-bottom: 1.5rem; display: flex; flex-wrap: wrap; gap: 0.5rem;">
                ${Object.entries(byCategory)
                    .map(
                        ([cat, count]) =>
                            `<span class="badge badge-info">${esc(cat.replace(/-/g, ' '))}: ${count}</span>`
                    )
                    .join('')}
            </div>`;
        const tableHtml = `
            <table class="data-table">
                <thead><tr><th>Category</th><th>Location</th><th>Month</th><th>Outcome</th></tr></thead>
                <tbody>
                    ${crimes
                        .slice(0, 50)
                        .map(
                            (c) => `
                        <tr>
                            <td>${esc((c.category || '-').replace(/-/g, ' '))}</td>
                            <td>${esc(c.street_name || c.location_name || '-')}</td>
                            <td>${esc(c.month || '-')}</td>
                            <td>${esc(c.outcome_status || 'Under investigation')}</td>
                        </tr>`
                        )
                        .join('')}
                </tbody>
            </table>
            ${crimes.length > 50 ? `<p class="text-muted" style="margin-top: 1rem;">Showing 50 of ${crimes.length} crimes</p>` : ''}`;

        this.containers.crimes.innerHTML = summaryHtml + tableHtml;
    }

    renderCorrelations(correlations) {
        if (!correlations.length) {
            this.containers.correlations.innerHTML = this.emptyState(
                'No correlations found between results'
            );
            return;
        }
        this.containers.correlations.innerHTML = `
            <div class="correlations-list">
                ${correlations.map((c) => this.correlationItem(c)).join('')}
            </div>
            <div id="graph-container">
                <canvas id="correlation-graph"></canvas>
            </div>`;
        this.drawCorrelationGraph(correlations);
    }

    correlationItem(correlation) {
        const esc = window.OSINTState.escapeHtml;
        const confidence = Math.round(correlation.confidence * 100);
        let confidenceClass = 'confidence-low';
        if (confidence >= 80) confidenceClass = 'confidence-high';
        else if (confidence >= 60) confidenceClass = 'confidence-medium';

        return `
            <div class="correlation-item">
                <div class="correlation-confidence ${confidenceClass}">${confidence}%</div>
                <div class="correlation-detail">
                    <div class="correlation-link">
                        <span class="badge badge-info">${esc(correlation.source_type)}</span>
                        -&gt;
                        <span class="badge badge-info">${esc(correlation.target_type)}</span>
                        <span class="text-muted">(${esc(correlation.link_type)})</span>
                    </div>
                    <div class="correlation-evidence">
                        ${(correlation.evidence || []).map((e) => esc(e)).join('<br>')}
                    </div>
                </div>
            </div>`;
    }

    drawCorrelationGraph(correlations) {
        const canvas = document.getElementById('correlation-graph');
        if (!canvas) return;
        const ctx = canvas.getContext('2d');
        const container = document.getElementById('graph-container');
        canvas.width = container.offsetWidth || 600;
        canvas.height = 400;

        const entities = new Set();
        correlations.forEach((c) => {
            entities.add(c.source_type);
            entities.add(c.target_type);
        });

        const centerX = canvas.width / 2;
        const centerY = canvas.height / 2;
        const radius = Math.max(40, Math.min(centerX, centerY) - 80);
        const entityArray = Array.from(entities);
        const positions = {};

        entityArray.forEach((entity, i) => {
            const angle = (i / entityArray.length) * 2 * Math.PI - Math.PI / 2;
            positions[entity] = {
                x: centerX + radius * Math.cos(angle),
                y: centerY + radius * Math.sin(angle),
            };
        });

        correlations.forEach((c) => {
            const from = positions[c.source_type];
            const to = positions[c.target_type];
            if (!from || !to) return;
            ctx.beginPath();
            ctx.moveTo(from.x, from.y);
            ctx.lineTo(to.x, to.y);
            ctx.strokeStyle =
                c.confidence >= 0.8 ? '#38a169' : c.confidence >= 0.6 ? '#d69e2e' : '#e53e3e';
            ctx.lineWidth = 2 + c.confidence * 3;
            ctx.globalAlpha = 0.6;
            ctx.stroke();
            ctx.globalAlpha = 1;
        });

        const colors = {
            company: '#3182ce',
            person: '#38a169',
            vehicle: '#d69e2e',
            legal_case: '#e53e3e',
            contract: '#805ad5',
        };
        entityArray.forEach((entity) => {
            const pos = positions[entity];
            ctx.beginPath();
            ctx.arc(pos.x, pos.y, 30, 0, 2 * Math.PI);
            ctx.fillStyle = colors[entity] || '#718096';
            ctx.fill();
            ctx.strokeStyle = '#fff';
            ctx.lineWidth = 3;
            ctx.stroke();

            ctx.fillStyle = '#2d3748';
            ctx.font = 'bold 12px sans-serif';
            ctx.textAlign = 'center';
            ctx.fillText(entity.replace('_', ' ').toUpperCase(), pos.x, pos.y + 50);
        });
    }

    async viewCompany(companyNumber) {
        if (this.modalAbortController) {
            this.modalAbortController.abort();
        }
        const controller = new AbortController();
        this.modalAbortController = controller;

        const nextState = this.dispatch({ type: 'MODAL_START', companyNumber });
        const requestId = nextState.modal.requestId;

        try {
            const url = `/api/company/${encodeURIComponent(companyNumber)}?include_officers=true&include_filings=true`;
            const response = await fetch(url, { signal: controller.signal });
            if (!response.ok) {
                let detail = `Failed to load company (${response.status})`;
                try {
                    const body = await response.json();
                    if (body && body.detail !== undefined) {
                        detail = window.OSINTState.formatApiErrorDetail(body.detail, detail);
                    }
                } catch {
                    // Non-JSON error body
                }
                throw new Error(detail);
            }
            const company = await response.json();
            this.dispatch({ type: 'MODAL_SUCCESS', requestId, company });
        } catch (error) {
            const isAbort = error && error.name === 'AbortError';
            this.dispatch({
                type: 'MODAL_ERROR',
                requestId,
                isAbort,
                error: error ? error.message : 'Failed to load company',
            });
            if (!isAbort && this.state.modal.requestId === requestId) {
                this.showNotification(`Error loading company: ${error.message}`, 'error');
            }
        } finally {
            if (this.modalAbortController === controller) {
                this.modalAbortController = null;
            }
        }
    }

    closeModal() {
        if (this.modalAbortController) {
            this.modalAbortController.abort();
            this.modalAbortController = null;
        }
        this.dispatch({ type: 'MODAL_CLOSE' });
    }

    renderModal(modalState) {
        if (modalState.phase === 'closed') {
            if (this.activeModalEl) {
                this.activeModalEl.remove();
                this.activeModalEl = null;
            }
            return;
        }

        const esc = window.OSINTState.escapeHtml;
        if (!this.activeModalEl) {
            const overlay = document.createElement('div');
            overlay.className = 'modal-overlay';
            overlay.addEventListener('click', (e) => {
                if (e.target === overlay || e.target.closest('.modal-close')) {
                    this.closeModal();
                }
            });
            document.body.appendChild(overlay);
            this.activeModalEl = overlay;
        }

        if (modalState.phase === 'loading') {
            this.activeModalEl.innerHTML = `
                <div class="modal">
                    <div class="modal-header">
                        <h2>Loading company ${esc(modalState.companyNumber)}...</h2>
                        <button class="modal-close" type="button">x</button>
                    </div>
                    <div class="modal-body">
                        <div class="spinner"></div>
                    </div>
                </div>`;
            return;
        }

        if (modalState.phase === 'error') {
            this.activeModalEl.innerHTML = `
                <div class="modal">
                    <div class="modal-header">
                        <h2>Company Lookup Error</h2>
                        <button class="modal-close" type="button">x</button>
                    </div>
                    <div class="modal-body">
                        <p class="text-danger">${esc(modalState.error)}</p>
                    </div>
                </div>`;
            return;
        }

        const company = modalState.company || {};
        const officers = company.officers || [];
        const filings = company.filings || [];
        this.activeModalEl.innerHTML = `
            <div class="modal">
                <div class="modal-header">
                    <h2>${esc(company.company_name)}</h2>
                    <button class="modal-close" type="button">x</button>
                </div>
                <div class="modal-body">
                    <h3>Company Details</h3>
                    <p><strong>Number:</strong> ${esc(company.company_number)}</p>
                    <p><strong>Status:</strong> ${esc(company.company_status || '-')}</p>
                    <p><strong>Type:</strong> ${esc(company.company_type || '-')}</p>
                    <p><strong>Incorporated:</strong> ${esc(this.formatDate(company.date_of_creation))}</p>
                    ${
                        company.registered_office_address
                            ? `<p><strong>Address:</strong> ${esc(this.formatAddress(company.registered_office_address))}</p>`
                            : ''
                    }
                    ${
                        officers.length
                            ? `<h3>Officers (${officers.length})</h3>
                               <ul>${officers
                                   .slice(0, 10)
                                   .map(
                                       (o) =>
                                           `<li>${esc(o.name)} - ${esc(o.role)} ${
                                               o.resigned_on ? '(Resigned)' : '(Active)'
                                           }</li>`
                                   )
                                   .join('')}</ul>`
                            : ''
                    }
                    ${
                        filings.length
                            ? `<h3>Recent Filings</h3>
                               <ul>${filings
                                   .slice(0, 5)
                                   .map(
                                       (f) =>
                                           `<li>${esc(f.date || '-')}: ${esc(f.description || 'Filing')}</li>`
                                   )
                                   .join('')}</ul>`
                            : ''
                    }
                </div>
            </div>`;
    }

    searchQuery(query) {
        if (!query) return;
        this.searchInput.value = query;
        this.performSearch();
    }

    async exportResults(format) {
        const current = this.state.search.data;
        if (!current) {
            this.showNotification('No results to export', 'warning');
            return;
        }

        try {
            const { params } = window.OSINTState.buildSearchParams(
                current.query,
                this.getOptionValues(),
                { format, max_results: 20 }
            );
            const response = await fetch(`/api/export?${params.toString()}`);
            if (!response.ok) {
                let detail = `Export failed (${response.status})`;
                try {
                    const body = await response.json();
                    if (body && body.detail !== undefined) {
                        detail = window.OSINTState.formatApiErrorDetail(body.detail, detail);
                    }
                } catch {
                    // Non-JSON error body
                }
                throw new Error(detail);
            }
            const data = await response.json();

            const blob = new Blob([data.content], { type: 'text/plain;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `osint-report-${Date.now()}.${format === 'markdown' ? 'md' : format}`;
            a.click();
            URL.revokeObjectURL(url);

            this.showNotification(`Exported as ${format.toUpperCase()}`, 'success');
        } catch (error) {
            this.showNotification(`Export failed: ${error.message}`, 'error');
        }
    }

    showNotification(message, type = 'info') {
        const colors = {
            success: '#38a169',
            warning: '#d69e2e',
            error: '#e53e3e',
            info: '#3182ce',
        };
        const notification = document.createElement('div');
        notification.style.cssText = `
            position: fixed;
            top: 20px;
            right: 20px;
            padding: 1rem 1.5rem;
            background: ${colors[type] || colors.info};
            color: white;
            border-radius: 8px;
            box-shadow: 0 4px 12px rgba(0,0,0,0.2);
            z-index: 2000;
            animation: slideIn 0.3s ease;
        `;
        notification.textContent = message;
        document.body.appendChild(notification);

        setTimeout(() => {
            notification.style.animation = 'slideOut 0.3s ease';
            setTimeout(() => notification.remove(), 300);
        }, 3000);
    }

    emptyState(message) {
        const esc = window.OSINTState.escapeHtml;
        return `
            <div class="empty-state">
                <div class="empty-state-icon">🔍</div>
                <p>${esc(message)}</p>
            </div>`;
    }

    formatDate(dateStr) {
        if (!dateStr) return '-';
        const d = new Date(dateStr);
        if (Number.isNaN(d.getTime())) return String(dateStr);
        return d.toLocaleDateString('en-GB');
    }

    formatCurrency(value) {
        if (value === null || value === undefined || value === '') return '-';
        return new Intl.NumberFormat('en-GB', {
            style: 'currency',
            currency: 'GBP',
            maximumFractionDigits: 0,
        }).format(value);
    }

    formatAddress(addr) {
        if (!addr) return '-';
        const parts = [
            addr.address_line_1,
            addr.address_line_2,
            addr.locality,
            addr.region,
            addr.postal_code,
        ].filter(Boolean);
        return parts.join(', ');
    }
}

const style = document.createElement('style');
style.textContent = `
    @keyframes slideIn {
        from { transform: translateX(100%); opacity: 0; }
        to { transform: translateX(0); opacity: 1; }
    }
    @keyframes slideOut {
        from { transform: translateX(0); opacity: 1; }
        to { transform: translateX(100%); opacity: 0; }
    }
`;
document.head.appendChild(style);

let app;
document.addEventListener('DOMContentLoaded', () => {
    app = new OSINTApp();
});
