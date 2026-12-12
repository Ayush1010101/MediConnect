import { useEffect, useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import landingPageUrl from './LumIQ_v2.html?url';

export default function LandingPage() {
  const navigate = useNavigate();
  const iframe = useRef(null);

  useEffect(() => {
    const handleMessage = (e) => {
      if (e.origin === window.location.origin && e.source === iframe.current?.contentWindow && e.data === 'go-to-dashboard') {
        navigate('/dashboard');
      }
    };
    window.addEventListener('message', handleMessage);
    return () => window.removeEventListener('message', handleMessage);
  }, [navigate]);

  return (
    <iframe
      ref={iframe}
      src={landingPageUrl}
      title="LumIQ Landing Page"
      style={{
        position: 'fixed',
        top: 0,
        left: 0,
        width: '100%',
        height: '100%',
        border: 'none',
        margin: 0,
        padding: 0,
        overflow: 'hidden',
      }}
    />
  );
}
