const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const roles = [
  {role: 'naver-editor', display: 100, vncPort: 5901, novncPort: 6081},
  {role: 'tistory-editor', display: 101, vncPort: 5902, novncPort: 6082},
  {role: 'naver-engage', display: 102, vncPort: 5903, novncPort: 6083},
  {role: 'tistory-engage', display: 103, vncPort: 5904, novncPort: 6084},
];

const base = {
  cwd: ROOT,
  autorestart: true,
  restart_delay: 3000,
  max_restarts: 20,
  kill_timeout: 5000,
};

module.exports = {
  apps: [
    {
      ...base,
      name: 'blogflow-novnc-router',
      script: './scripts/novnc-role-router.mjs',
      interpreter: 'node',
      env: {BLOGFLOW_NOVNC_ROUTER_PORT: '6080'},
    },
    ...roles.flatMap(({role, display, vncPort, novncPort}) => [
    {
      ...base,
      name: `blogflow-xvfb-${role}`,
      script: './scripts/start-xvfb.sh',
      interpreter: '/bin/bash',
      env: {BLOGFLOW_DISPLAY_NUMBER: String(display)},
    },
    {
      ...base,
      name: `blogflow-vnc-${role}`,
      script: './scripts/start-x11vnc.sh',
      interpreter: '/bin/bash',
      env: {DISPLAY: `:${display}`, BLOGFLOW_VNC_PORT: String(vncPort)},
    },
    {
      ...base,
      name: `blogflow-novnc-${role}`,
      script: './scripts/start-novnc.sh',
      interpreter: '/bin/bash',
      env: {BLOGFLOW_NOVNC_PORT: String(novncPort), BLOGFLOW_VNC_PORT: String(vncPort)},
    },
    {
      ...base,
      name: `blogflow-browser-${role}`,
      script: './scripts/start-server-browser.sh',
      interpreter: '/bin/bash',
      env: {
        DISPLAY: `:${display}`,
        BLOGFLOW_PORT: '8777',
        BLOGFLOW_BROWSER_ROLE: role,
        BLOGFLOW_STATE_FILE: `data/server-browser-state-${role}.json`,
      },
    },
    ]),
  ],
};
