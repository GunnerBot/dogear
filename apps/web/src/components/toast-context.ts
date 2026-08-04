/**
 * Toast context and hook, split from the provider component so the component
 * module exports only components (keeps React Fast Refresh happy).
 */
import {createContext, useContext} from 'react';

export type ToastVariant = 'success' | 'error';

export interface ToastOptions {
  variant: ToastVariant;
  title: string;
}

export type ShowToast = (options: ToastOptions) => void;

export const ToastContext = createContext<ShowToast | null>(null);

/** Push a toast from anywhere under a `ToastProvider`. */
export function useToast(): ShowToast {
  const show = useContext(ToastContext);
  if (!show) {
    throw new Error('useToast must be used within a ToastProvider');
  }
  return show;
}
