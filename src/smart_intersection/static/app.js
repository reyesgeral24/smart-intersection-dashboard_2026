'use strict';

const $ = (selector) => document.querySelector(selector);
const all = (selector) => [...document.querySelectorAll(selector)];
const headings = {
  overview: ['Control Center', 'Physical robots and digital twin management'],
  robots: ['Robots', 'ROS1 telemetry and Jetson sessions'],
  scenarios: ['Scenarios', 'Save → Deploy → Verify → Run'],
  infrastructure: ['Infrastructure', 'KUKSA, Eclipse Ditto and Mosquitto'],
  carla: ['CARLA', 'Simulator and Ditto mirror'],
  safety: ['AI Safety', 'Collision metrics and experiment results'],
  settings: ['Settings', 'Local installation'],
};
const labels = {
  safe_left_turn: 'Safe Left Turn', unsafe_left_turn: 'Unsafe Left Turn',
  occluded_left_turn: 'Occluded Left Turn', forward_test: 'Forward · ROSMASTER 2',
};
const fieldLabels = {
  linear_speed_mps: 'Linear speed (m/s)', turn_rate_radps: 'Turn rate (rad/s)',
  approach_m: 'Approach (m)', entry_m: 'Entry (m)', exit_m: 'Exit (m)',
  turn_degrees: 'Turn angle (°)', turn_time_adjustment_s: 'Turn time adjustment (s)',
  car2_start_pad: 'ROSMASTER 2 start pad',
  car2_speed_mps: 'ROSMASTER 2 speed (m/s)', car2_segment_a_m: 'Forward A (m)',
  car2_segment_b_m: 'Forward B (m)', obstacle_length_m: 'Obstacle length (m)',
  obstacle_width_m: 'Obstacle width (m)', obstacle_pad: 'Obstacle position',
  obstacle_notes: 'Obstacle notes',
  forward_speed_mps: 'Forward speed (m/s)', forward_distance_m: 'Distance per segment (m)',
};
const robotNames = {rosmaster_1: 'ROSMASTER 1', rosmaster_2: 'ROSMASTER 2'};
const robotActions = {
  start: 'Start',
  stop_processes: 'Stop Processes',
  restart: 'Restart',
  diagnostics: 'Diagnostics',
  disable_motion: 'Disable Motion',
  stop_motion: 'Stop Motion',
};
let token;
let saved;
let dirty = false;
let busy = false;
let supervising;
let latest;
let renderedRobots = '';
let clearancePrompt = false;
let currentPage = 'overview';
const generations = {};

function node(tag, text, css) {
  const item = document.createElement(tag);
  if (text !== undefined && text !== null) item.textContent = text;
  if (css) item.className = css;
  return item;
}

function selectOptions(select, entries, selected) {
  select.replaceChildren(...entries.map(([value, text]) => new Option(text, value)));
  if (selected) select.value = selected;
}

for (const selector of ['#overview-scenario', '#scenario-select']) {
  selectOptions($(selector), Object.entries(labels));
}

async function api(path, method = 'GET', body = undefined) {
  const headers = {};
  if (method !== 'GET') headers['x-control-token'] = token;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  });
  const content = await response.text();
  let data;
  try {
    data = JSON.parse(content);
  } catch (error) {
    throw new Error(`The dashboard server returned HTTP ${response.status}. Check the dashboard terminal for details.`);
  }
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : 'Request rejected');
  }
  return data;
}

let noticeTimeout;
function notice(text, error = false) {
  const element = $('#notice');
  element.hidden = false;
  element.textContent = text;
  element.classList.toggle('error', error);
  clearTimeout(noticeTimeout);
  if (!error) noticeTimeout = setTimeout(() => { element.hidden = true; }, 4000);
}

function navigate(page) {
  if (!(page in headings)) page = 'overview';
  currentPage = page;
  all('.page').forEach((section) => section.classList.toggle('active', section.id === page));
  all('.nav').forEach((button) => {
    const selected = button.dataset.page === page;
    button.classList.toggle('active', selected);
    if (selected) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  [$('#page-title').textContent, $('#subtitle').textContent] = headings[page];
}

function runButtons() {
  const run = latest?.run;
  const active = Boolean(run?.run_id);
  const unsafe = $('#scenario-select').value === 'unsafe_left_turn';
  $('#moving-robot-field').hidden = unsafe;
  $('#unsafe-run-help').hidden = !unsafe;
  const first = latest?.robots?.find((robot) => robot.id === 'rosmaster_1');
  const bothReady = latest?.robots?.length === 2 && latest.robots.every((robot) => robot.ready);
  all('[data-scenario-op]').forEach((button) => {
    const op = button.dataset.scenarioOp;
    const allVerified = saved && Object.values(saved.verified).every(Boolean);
    if (op === 'begin') {
      button.textContent = unsafe ? 'Start both robots' : 'Run';
      button.hidden = unsafe && active;
    }
    if (op === 'next') {
      button.hidden = unsafe && !active;
      button.textContent = !unsafe ? 'Run next stage'
        : run?.opening_stages?.length ? 'Both robots advancing'
        : run?.phase_robot === 'rosmaster_2' ? 'Continue ROSMASTER 2' : 'Continue ROSMASTER 1';
    }
    button.disabled = busy || dirty ||
      (op === 'begin' && (!allVerified || !!saved.geometry_error || active ||
        (unsafe && (!bothReady || !first?.armed || !$('#operator-confirm').checked)))) ||
      (op === 'next' && (!supervising || run?.stage_in_progress === true)) ||
      (['deploy', 'verify'].includes(op) && active);
  });
  $('#scenario-select').disabled = busy || active;
  $('#load-demo').disabled = busy || active;
  $('#scenario-robot').disabled = active;
  $('#arm').disabled = busy || dirty || active;
}

function specifications(settings) {
  $('#overview-plan').replaceChildren(
    ...(settings.scenario_id === 'forward_test' ? [
      ['Forward speed', settings.forward_speed_mps.toFixed(2) + ' m/s'],
      ['Distance per segment', settings.forward_distance_m.toFixed(2) + ' m'],
    ] : [
      ['Linear speed', settings.linear_speed_mps.toFixed(2) + ' m/s'],
      ['Turn angle', settings.turn_degrees + '°'],
      ['Approach', settings.approach_m.toFixed(2) + ' m'],
    ]).map(([label, value]) => {
      const column = node('div');
      column.append(node('small', label), node('strong', value));
      return column;
    }),
  );
}

function renderPlans() {
  const list = Object.entries(saved.plans).map(([robot, plan]) => {
    const block = node('div', undefined, 'plan robot-plan ' + (robot === 'rosmaster_2' ? 'robot-two' : 'robot-one'));
    block.append(node('strong', robotNames[robot]),
      node('span', saved.verified[robot] ? 'Remote revision verified' : 'Verification required', 'muted'));
    if (!plan.stages.length) block.append(node('p', 'Stationary'));
    if (robot === 'rosmaster_1' && ['safe_left_turn', 'unsafe_left_turn'].includes(plan.scenario)) {
      block.append(node('p', 'Stops at the line, then proceeds to W5 in one continuous maneuver.', 'muted'));
    }
    for (const [label, speed, turn, duration] of plan.stages) {
      block.append(node('div', `${label} · ${speed.toFixed(2)} m/s · ${turn.toFixed(2)} rad/s · ${duration.toFixed(2)} s`));
    }
    return block;
  });
  $('#plans').replaceChildren(...list);
  runButtons();
}

async function loadScenario(demo = false) {
  const id = $('#scenario-select').value;
  saved = await api('/api/control/scenarios/' + id + (demo ? '?demo=true' : ''));
  dirty = demo;
  $('#load-demo').hidden = !['safe_left_turn', 'unsafe_left_turn'].includes(id);
  const {settings, bounds, plans} = saved;
  const fields = [...Object.keys(fieldLabels)].filter((key) => {
    if (id === 'forward_test') return key.startsWith('forward_');
    if (key.startsWith('forward_')) return false;
    if (key === 'turn_time_adjustment_s') return id === 'safe_left_turn' || id === 'unsafe_left_turn';
    if (key.startsWith('car2_')) return key === 'car2_start_pad' ? id !== 'safe_left_turn' : id === 'unsafe_left_turn';
    if (key.startsWith('obstacle_')) return id === 'occluded_left_turn';
    return true;
  });
  const sections = id === 'unsafe_left_turn'
    ? [
      ['ROSMASTER 1', 'S6 → W5', 'robot-one', fields.filter((key) => !key.startsWith('car2_'))],
      ['ROSMASTER 2', 'N3 → S5', 'robot-two', fields.filter((key) => key.startsWith('car2_'))],
    ]
    : id === 'occluded_left_turn'
      ? [
        ['ROSMASTER 1', 'S6 → W5', 'robot-one', fields.filter((key) => !key.startsWith('car2_') && !key.startsWith('obstacle_'))],
        ['ROSMASTER 2', 'Stationary', 'robot-two', fields.filter((key) => key.startsWith('car2_') || key.startsWith('obstacle_'))],
      ]
      : [[id === 'forward_test' ? 'ROSMASTER 2' : 'ROSMASTER 1', '',
        id === 'forward_test' ? 'robot-two' : 'robot-one', fields]];
  const shortLabels = {
    car2_start_pad: 'Start pad',
    car2_speed_mps: 'Linear speed (m/s)',
    car2_segment_a_m: 'Straight segment A (m)',
    car2_segment_b_m: 'Straight segment B (m)',
  };
  function editorField(key) {
    const label = id === 'unsafe_left_turn' ? (shortLabels[key] || fieldLabels[key]) : fieldLabels[key];
    const field = node('label', label, 'field');
    const input = node('input');
    input.name = key;
    const range = bounds[key] || (['obstacle_length_m', 'obstacle_width_m'].includes(key) ? [.01, 5] : null);
    if (range) {
      input.type = 'number';
      input.min = range[0];
      input.max = range[1];
      input.step = 'any';
      input.required = Boolean(bounds[key]);
    } else {
      input.maxLength = 300;
    }
    input.value = settings[key] ?? '';
    field.append(input);
    if (key === 'turn_time_adjustment_s') {
      field.append(node('small', '0 uses the angle and turn rate alone. Save to update the stage plan.', 'muted'));
    }
    return field;
  }
  $('#scenario-fields').replaceChildren(...sections.map(([name, route, tone, keys]) => {
    const card = node('fieldset', undefined, 'robot-loadout ' + tone);
    card.append(node('legend', name));
    if (route) card.append(node('p', route, 'robot-route'));
    const grid = node('div', undefined, 'editor-grid');
    if (id === 'occluded_left_turn' && tone === 'robot-two') {
      grid.append(editorField('car2_start_pad'));
      grid.append(node('h3', 'Obstacle setup', 'obstacle-setup-heading'));
      grid.append(...keys.filter((key) => key.startsWith('obstacle_')).map(editorField));
    } else {
      grid.append(...keys.map(editorField));
    }
    card.append(grid);
    return card;
  }));
  const movingRobots = Object.keys(plans).filter((key) => plans[key].stages.length);
  // Unsafe keeps ROSMASTER 1 as the session owner while the backend changes the active robot.
  const robotOptions = id === 'unsafe_left_turn'
    ? [['rosmaster_1', 'ROSMASTER 1 + ROSMASTER 2']]
    : movingRobots.map((key) => [key, robotNames[key]]);
  selectOptions($('#scenario-robot'), robotOptions);
  $('#geometry').textContent = (id === 'forward_test'
    ? 'ROSMASTER 2 · two confirmed straight movement stages'
    : 'S6 start · 24 pads · 0.60 m per pad · 0.34 × 0.19 m robot') +
    (saved.geometry_error ? ' · ' + saved.geometry_error : '');
  $('#overview-scenario').value = id;
  specifications(settings);
  renderPlans();
}

async function work(action) {
  if (busy) return;
  busy = true;
  runButtons();
  try { await action(); } catch (error) { notice(error.message, true); }
  finally { busy = false; runButtons(); }
}

async function robotAction(robot, action, payload = {}) {
  const result = await api(`/api/robots/${robot}/${action}`, 'POST', payload);
  notice(`${robotNames[robot]} · ${action === 'diagnostics' ? result.detail || result.state : 'Request acknowledged'}`);
  await refresh();
}

async function scenarioAction(op) {
  const scenario = $('#scenario-select').value;
  const robot = $('#scenario-robot').value;
  const authorized = $('#operator-confirm').checked;
  const crossing_clear = op === 'next' && clearancePrompt && authorized;
  const startBoth = scenario === 'unsafe_left_turn' && op === 'begin';
  if (startBoth && !(await api('/api/health')).unsafe_parallel_start) {
    throw new Error('Restart the dashboard to load simultaneous Unsafe startup.');
  }
  const result = await api(`/api/control/scenarios/${scenario}/${op}`, 'POST',
    {robot, authorized, crossing_clear, operator_key: supervising?.key});
  if (op === 'begin') supervising = {robot, scenario, key: result.operator_key};
  if (startBoth) {
    $('#operator-confirm').checked = false;
    await api('/api/control/scenarios/unsafe_left_turn/next', 'POST',
      {robot, authorized, operator_key: supervising.key});
  }
  if (['begin', 'next'].includes(op)) $('#operator-confirm').checked = false;
  if (['deploy', 'verify'].includes(op)) {
    saved = await api('/api/control/scenarios/' + scenario);
    renderPlans();
  }
  notice(startBoth ? 'Both straight stages started' : {deploy: 'Saved plans deployed', verify: 'Remote revisions verified',
    begin: 'Run authorized. Confirm the track and start the first stage.',
    next: result.robot ? `${robotNames[result.robot]} · Stage request acknowledged` : 'Stage request acknowledged'}[op]);
  await refresh();
}

function robotDiagnostic(message) {
  if (!message) return '—';
  if (message.includes('Original controller owns USB')) {
    return 'The original controller is using the USB port. With the robot stationary, select Release USB and click Start.';
  }
  if (message.includes('USB owned by another process') || message.includes('USB still occupied')) {
    return 'USB port in use. Close the program using the board or click Stop Processes in the dashboard session that controls it. Then reconnect.';
  }
  if (message.includes('Select one verified serial device')) {
    return 'The Jetson could not identify the motor board port. Check the USB cable and power. If multiple ports are listed, verify the path in robots.json.';
  }
  if (/Host key verification failed|REMOTE HOST IDENTIFICATION HAS CHANGED/i.test(message)) {
    return `OpenSSH rejected this Jetson host key. Verify its fingerprint, then connect once from this computer with ssh user@IP. ${message}`;
  }
  if (/Permission denied \(publickey|No more authentication methods/i.test(message)) {
    return `SSH key authentication failed. Add the public key to the Jetson and make its private key available to this dashboard user. ${message}`;
  }
  if (/OpenSSH exited|Connection timed out|SSH did not open/i.test(message)) {
    return `SSH did not open a session. Check the Jetson address, network reachability, and SSH key access. ${message}`;
  }
  if (message.includes('Complete any SSH prompts')) {
    return 'Complete the SSH host-key or authentication prompt in the Windows terminal.';
  }
  return message;
}

function readouts(div, rows) {
  div.replaceChildren(...rows.flatMap(([key, val]) => [node('dt', key), node('dd', val)]));
}

function connectRobot(robot, operation, askForAddress = false) {
  const release = document.getElementById(robot.id).querySelector('.release-original');
  const savedAddress = robot.ssh_address || localStorage.getItem('jetson-ip-' + robot.id);
  let address = savedAddress;
  if (!address || askForAddress) {
    const defaultAddress = robot.id === 'rosmaster_1' ? '192.168.0.101' : '192.168.0.103';
    const entered = window.prompt('Jetson IP for ' + robotNames[robot.id], address || defaultAddress);
    if (entered === null || !entered.trim()) return;
    address = entered.trim();
  }
  const releaseOriginal = release.checked;
  release.checked = false;
  return robotAction(robot.id, operation, {address, release_original: releaseOriginal});
}

function renderRobots(robots) {
  const ids = robots.map((robot) => robot.id).join(',');
  if (ids !== renderedRobots) {
    renderedRobots = ids;
    $('#robot-cards').replaceChildren(...robots.map((robot) => {
      const card = node('article', undefined, 'panel robot-card');
      card.id = robot.id;
      card.append(node('h2', robotNames[robot.id]), node('dl', undefined, 'readouts'));
      const actions = node('div', undefined, 'action-bar');
      for (const [op, label] of Object.entries(robotActions)) {
        const button = node('button', label, op === 'stop_motion' ? 'danger' : 'outline');
        button.addEventListener('click', () => {
          if (op.startsWith('stop') || op === 'disable_motion') robotAction(robot.id, op).catch((e) => notice(e.message, true));
          else work(() => {
            const current = latest?.robots?.find((item) => item.id === robot.id);
            if ((op === 'start' || op === 'restart') && current?.terminal) {
              return connectRobot(current, op);
            }
            return robotAction(robot.id, op);
          });
        });
        actions.append(button);
      }
      if (robot.terminal) {
        const manual = node('button', 'Change IP and connect', 'outline');
        manual.addEventListener('click', () => work(() => {
          const current = latest?.robots?.find((item) => item.id === robot.id) || robot;
          return connectRobot(current, 'start', true);
        }));
        actions.append(manual);
        const release = node('input', undefined, 'release-original');
        release.type = 'checkbox';
        const label = node('label');
        label.append(release, ' Robot stationary · Release USB if the original controller is using it');
        actions.append(label);
      }
      card.append(actions);
      return card;
    }));
  }
  $('#fleet-summary').replaceChildren(...robots.map((robot) => {
    const card = node('div', undefined, 'panel mini');
    const status = node('small', robot.ready ? 'Telemetry live' : robot.state);
    status.prepend(node('span', '', `dot ${robot.ready ? 'ok' : 'muted'}`));
    card.append(node('strong', robotNames[robot.id]), status);
    return card;
  }));
  for (const robot of robots) {
    if (robot.terminal && robot.ssh_address && robot.serial) {
      localStorage.setItem('jetson-ip-' + robot.id, robot.ssh_address);
    }
    const data = robot.telemetry;
    readouts(document.getElementById(robot.id).querySelector('dl'), [
      ['Connection', robot.state],
      ['Jetson IP', robot.ssh_address || '—'],
      ['Serial device', robot.serial || '—'],
      ['USB ownership', robotDiagnostic(robot.usb_check)],
      ['Telemetry', robot.ready ? `Live · sequence ${robot.sequence}` : 'Unavailable'],
      ['ROS1 receipt age', robot.ready && robot.age_s != null ? robot.age_s.toFixed(2) + ' s' : '—'],
      ['Board voltage', Number.isFinite(data?.battery_v) ? data.battery_v.toFixed(2) + ' V' : '—'],
      ['Command (m/s, rad/s)', data?.applied_command?.join(', ') ?? '—'],
      ['Native accelerometer', data?.accel_native?.map((value) => value.toFixed(3)).join(', ') ?? '—'],
      ['Native gyroscope', data?.gyro_native?.map((value) => value.toFixed(3)).join(', ') ?? '—'],
      ['Native motion estimate', data?.motion_native?.map((value) => value.toFixed(3)).join(', ') ?? '—'],
      ['Motion authorization', robot.armed ? 'Enabled' : 'Disabled'],
     // ['ROS1 → MQTT', robot.pose_bridge],
      ['Driver output', robotDiagnostic(robot.detail)],
    ]);
  }
}

function renderInfrastructure(status) {
  const names = {ditto: 'Eclipse Ditto', mqtt: 'Mosquitto', carla: 'CARLA'};
  const rows = Object.entries(names).map(([key, label]) => {
    const service = status.services[key];
    return [label, service ? service.detail : 'Checking…'];
  });
  rows.push(...Object.entries(status.errors).map(([key, detail]) => [key, detail]));
  rows.push(...Object.entries(status.pipeline).map(([robot, detail]) => [`KUKSA · ${robotNames[robot]}`, detail]));
  if (!Object.keys(status.pipeline).length) rows.push(['KUKSA', 'Configure the per-robot telemetry pipeline']);
  const list = node('dl', undefined, 'readouts');
  readouts(list, rows);
  $('#services').replaceChildren(list);
  $('#carla-status').textContent = (status.services.carla?.detail ?? 'Checking…') +
    (status.owned_processes.mirror === true ? ' · Mirror process running' : '');
}

function runStatus(run, robots) {
  if (!run.run_id) return 'No active run';
  if (run.opening_stages?.length) return 'Opening stages · ' + run.opening_stages.map((id) => robotNames[id]).join(' + ');

  // The session owner stays fixed for authorization and heartbeat requests.
  const phaseRobot = run.phase_robot || run.robot;
  const robot = robots.find((item) => item.id === phaseRobot);
  if (!robot) return 'Run status unavailable';
  if (!run.phase_robot) return `${robotNames[phaseRobot]} · completed stages ${robot.stage_index}`;

  const stages = saved?.plans?.[phaseRobot]?.stages;
  const index = phaseRobot === 'rosmaster_2' && !run.forward_started ? 0 : robot.stage_index;
  const label = stages?.[index]?.[0];
  const progress = run.clearance_required ? 'Confirm intersection clearance'
    : run.stage_in_progress ? 'Stage in progress' : 'Next stage';
  return [progress, robotNames[phaseRobot], label].filter(Boolean).join(' · ');
}

async function refresh() {
  latest = await api('/api/status');
  const {robots, infrastructure, run} = latest;
  $('#availability').textContent = 'Control Center online';
  $('#availability').classList.add('online');
  for (const robot of robots) {
    if (saved?.verified[robot.id] && (robot.state !== 'connected' ||
        (robot.id in generations && generations[robot.id] !== robot.generation))) {
      saved.verified[robot.id] = false;
      renderPlans();
    }
    generations[robot.id] = robot.generation;
  }
  renderRobots(robots);
  if ($('#services') && $('#carla-status')) renderInfrastructure(infrastructure);
  if (!run.run_id) supervising = undefined;
  else if (supervising?.robot !== run.robot || supervising?.scenario !== run.scenario) supervising = undefined;
  const needsClearance = run.clearance_required === true;
  if (needsClearance !== clearancePrompt) {
    clearancePrompt = needsClearance;
    const checkbox = $('#operator-confirm');
    checkbox.checked = false;
    const label = checkbox.parentElement;
    label.replaceChildren(checkbox, needsClearance
      ? ' I am at the track. ROSMASTER 2 has cleared the intersection and stopped, the turn path is clear, and the physical stop is accessible.'
      : ' I am at the track, the route is clear, and the physical stop is accessible.');
  }
  $('#run-status').textContent = runStatus(run, robots);
  runButtons();
  if (currentPage === 'safety') {
    const assessment = await api('/api/ai/assessment');
    const values = assessment.metrics;
    $('#ai-state').textContent = values ? `Source: ${values.source.replaceAll('_', ' ')}` : 'Waiting for calibrated tracks';
    readouts($('#ai-metrics'), [
      ['Time to collision', values?.ttc_s == null ? '—' : values.ttc_s.toFixed(2) + ' s'],
      ['Minimum separation', values?.minimum_distance_m == null ? '—' : values.minimum_distance_m.toFixed(3) + ' m'],
      ['Risk', values ? (values.risk ? 'Potential collision' : 'No prediction within 2 s') : 'Unavailable'],
    ]);
  }
}

all('[data-page]').forEach((button) => button.onclick = () => navigate(button.dataset.page));
$('.brand').onclick = () => navigate('overview');
$('#hero-robot').onchange = () => {
  navigate('robots');
  const card = document.getElementById('rosmaster_' + ($('#hero-robot').selectedIndex + 1));
  card?.scrollIntoView({block: 'nearest'});
};
$('#overview-scenario').onchange = () => work(async () => {
  if (latest?.run?.run_id) throw new Error('Stop the scenario before switching');
  $('#scenario-select').value = $('#overview-scenario').value;
  await loadScenario();
});
$('#open-scenario').onclick = () => navigate('scenarios');
$('#scenario-select').onchange = () => work(loadScenario);
$('#operator-confirm').onchange = runButtons;
$('#discard').onclick = () => work(loadScenario);
$('#load-demo').onclick = () => work(async () => {
  await loadScenario(true);
  notice('Demo values loaded. Save before deployment.');
});
$('#scenario-form').oninput = (event) => {
  if (event.target.id !== 'scenario-select') { dirty = true; runButtons(); }
};
$('#scenario-form').onsubmit = (event) => {
  event.preventDefault();
  work(async () => {
    const fields = Object.fromEntries(all('#scenario-fields input').map((input) => [
      input.name, input.type === 'number' ? (input.value === '' ? null : input.valueAsNumber) : input.value,
    ]));
    await api('/api/control/scenarios/' + $('#scenario-select').value, 'PUT', fields);
    await loadScenario();
    notice('Scenario saved');
  });
};
all('[data-scenario-op]').forEach((button) => button.onclick = () => work(() => scenarioAction(button.dataset.scenarioOp)));
all('[data-infra]').forEach((button) => button.onclick = () => work(async () => {
  await api('/api/infrastructure/' + button.dataset.infra, 'POST');
  notice('Infrastructure request completed');
  await refresh();
}));
$('#arm').onclick = () => work(() => robotAction($('#scenario-robot').value, 'enable_motion',
  {authorized: $('#operator-confirm').checked}));
$('#stop-scenario').onclick = () => robotAction(latest?.run?.robot || $('#scenario-robot').value, 'stop_scenario')
  .catch((e) => notice(e.message, true));
$('#stop-all').onclick = async () => {
  const stops = await Promise.allSettled(Object.keys(robotNames).map((robot) => robotAction(robot, 'stop_motion')));
  const rejected = stops.find((stop) => stop.status === 'rejected');
  if (rejected) notice(rejected.reason.message, true);
};

async function initialize() {
  token = (await api('/api/control/session')).token;
  await loadScenario();
  await refresh();
  async function poll() {
    try {
      await refresh();
    } catch {
      $('#availability').textContent = 'Control Center offline';
      $('#availability').classList.remove('online');
    } finally {
      setTimeout(poll, 900);
    }
  }
  setTimeout(poll, 900);
  setInterval(() => {
    if (supervising && !document.hidden) {
      const {robot, scenario, key} = supervising;
      api(`/api/control/scenarios/${scenario}/heartbeat`, 'POST', {robot, operator_key: key}).catch(() => {});
    }
  }, 750);
}

initialize().catch((error) => notice(error.message, true));
