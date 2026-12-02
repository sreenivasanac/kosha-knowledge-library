/**
 * Every word of the landing page, in one place.
 *
 * The rule for this file: a headline may say where Kosha is going; every
 * sentence under it must be true of the code today. When a feature changes,
 * change its sentence here.
 */
import { APP_NAME } from '../constants';

export const HERO = {
  /** Two lines; the second is the one the page marks. */
  headline: ['Your bookmarks, organised', 'the way you would have.'],
  sub: `${APP_NAME} reads every post, picture and video you save on X and LinkedIn and files it under the tags you would have chosen. Then find any of it by word, by meaning or by asking.`,
  primary: 'Try the demo',
  secondary: 'Self-host it',
  reassure: 'Free and open source. It runs on your server, and your posts stay there.',
  demoCaption: 'A sample library of 12 invented posts, searched in your browser. Type your own query, or pick one.',
};

/** The three things only Kosha does together; each becomes a section. */
export const PILLARS = [
  {
    id: 'organise',
    kicker: 'Organise',
    title: 'Sorted as if you had sat down and done it',
    lead: 'You tell Kosha what you are collecting for. It proposes a tag tree, checks each post against each tag with a yes/no question, and files the ones it is sure of.',
    points: [
      'Tags nest without a depth limit, and a post can sit under several: one primary, one secondary, any number of others.',
      'A tag an agent invents stays “proposed” until you approve it. A tag you remove is remembered and not put back.',
      'Every tag carries a one-sentence definition, so the next thousand bookmarks are judged by the same rule.',
    ],
    status: 'In progress: learning your goals from how you correct it. Today you state them, or your agent does.',
  },
  {
    id: 'search',
    kicker: 'Search',
    title: 'Four ways to search, in one bar',
    lead: 'Each is good at something the others miss. Kosha runs them inside one another instead of making you choose.',
    points: [
      'Qualifiers narrow first, as in Gmail: author, tag, media, date, language, likes, domain.',
      'Keyword and meaning are ranked together, so a post turns up even when it uses other words than you typed.',
      'A yes/no check reads every result and keeps the ones that really are about your question.',
      'Ask answers in sentences, cites the post behind each one, and shows how it searched and what it cost.',
    ],
  },
  {
    id: 'agents',
    kicker: 'Agents',
    title: 'Built for an agent to operate',
    lead: 'One MCP tool takes a pipeline, the way a shell takes a pipe. The work happens on the server; the agent reads counts and the few fields it asks for.',
    points: [
      'Search, judge, group, count and tag in one call. Sorting 8,000 bookmarks costs an agent a few thousand tokens, not millions.',
      'Writes are guarded: up to 25 items apply at once, larger ones return a sample and wait for a confirmation, and every batch can be undone.',
      'Claude Code connects with one command. Any other MCP client works the same way.',
    ],
  },
];

export const MEDIA = {
  title: 'It reads the pictures and watches the videos',
  lead: 'Most saved posts say little in their text. The point is in the screenshot or the clip.',
  points: [
    'Each picture gets a short description; each video gets a transcript and a summary of what it shows.',
    'That text is searched, summarised and used for tagging like the post itself.',
    'Posts in other languages are shown in English, except the languages you choose to keep.',
  ],
  cost: 'Measured on a library of 6,500 pictures and videos: $2.30 in model calls.',
};

export const CAPTURE = {
  title: 'Save the way you already do',
  points: ['A Chrome extension copies your X bookmarks and LinkedIn saved posts while you look at them.', 'Backfill scrolls through years of old bookmarks for you, slowly.', 'Import a Raindrop export, a browser bookmarks file or any CSV of links.'],
};

export const KEYBOARD = {
  title: 'Hands on the keyboard',
  points: ['Move, tag, select and archive without reaching for the mouse.', 'The command palette runs any action by name.', 'Every key can be changed in Settings.'],
};

export const OWNERSHIP = {
  title: 'Your data stays yours',
  points: ['Export everything, or any search, as CSV, bookmarks HTML or JSON whenever you like.', `Nothing leaves your server except the AI calls you choose to turn on. With no keys set, ${APP_NAME} talks to nobody.`],
};

/**
 * Kosha beside the four products people compare it with. Taken from each
 * product's public pages on 2 December 2026; a cell says "no" only where
 * their own pages say so or show no such feature.
 */
export const COMPARE = {
  title: 'How it compares',
  note: 'From each product’s public pages, 2 December 2026. They change; check before you decide.',
  columns: [APP_NAME, 'Karakeep', 'Raindrop', 'Dewey', 'Tweetsmash'],
  rows: [
    ['Made for', 'X bookmarks and LinkedIn saves', 'Links, notes, images, PDFs', 'Web bookmarks', 'Bookmarks from nine social sites', 'X bookmarks'],
    ['Self-hosted, open source', 'Yes (MIT)', 'Yes (AGPL)', 'Apps open source; service hosted', 'No', 'No'],
    ['Price', 'Free; you pay your own AI calls', 'Free self-hosted; paid cloud', 'Free plan; paid Pro', 'Paid', 'Paid; free plan'],
    ['Search by meaning', 'Yes, mixed with keyword', 'Yes', 'Full-text (Pro)', 'Keyword', 'AI chat'],
    ['Tags that nest', 'Yes, any depth', 'Flat tags, lists', 'Nested collections', 'Folders', 'Labels'],
    ['Organising done for you', 'Agent-run, you approve', 'AI tags each bookmark', 'AI suggestions', 'AI sorting', 'AI labels'],
    ['Text from pictures and video', 'Yes', 'Pictures (OCR)', 'No', 'No', 'No'],
    ['MCP server for agents', 'Yes, pipeline tool', 'Yes', 'Yes', 'No', 'No'],
    ['Mobile apps, browser extensions', 'Chrome extension only', 'iOS, Android, three browsers', 'All platforms', 'Extensions', 'Extension'],
  ],
};
