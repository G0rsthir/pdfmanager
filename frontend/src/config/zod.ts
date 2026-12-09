import { z } from "zod";

// whether zon can JIT-compile fast object parsers
// false - requires CSP 'unsafe-eval'
z.config({ jitless: true });
