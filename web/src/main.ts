import './app';
import './app.css';

// Perkeep serves Open Sans itself, so the app reuses it.
const font = document.createElement('link');
font.rel = 'stylesheet';
font.href = '/ui/opensans/OpenSans.css';
document.head.append(font);
